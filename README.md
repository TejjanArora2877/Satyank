# Satyank: An Explainable RAG-based Grading System

**Satyank** is an on-premise, explainable subjective grading system built with **FastAPI**, **React**, **Hybrid Retrieval-Augmented Generation (RAG)**, **Bidirectional Natural Language Inference (NLI)**, and **Local Ollama LLM feedback**. Designed around the architecture in [`docs/Satyank_Architecture.png`](docs/Satyank_Architecture.png), Satyank evaluates single-question and multi-question student submissions (`.pdf`, `.docx`, `.txt`, pasted text, and `.zip` batches) against teacher-defined rubrics and institutional reference materials while keeping scoring deterministic, auditable, and air-gap compatible.

![Satyank System Architecture](docs/Satyank_Architecture.png)

---

## Key Capabilities

1. **Institutional Knowledge Base & Storage Reconciliation**
   - Ingests textbooks, lecture notes, and past solutions (`.pdf`, `.docx`, `.txt`) with automated **PII detection and redaction** (emails, phone numbers, SSNs, student IDs) and **Epistemic Logical Chunking (ELC)** (~150-word proposition-complete chunks preserving page numbers).
   - **Student answers** are graded as submitted, but the same personal details are redacted in everything kept or sent on: the stored grading record, the API response, batch results and the text sent to the LLM for feedback (`Preprocessor.redact_student_pii`; a student ID must contain a digit, so prose such as "the id uniquely identifies a row" is left alone). Records saved before this change are not rewritten.
   - Maintains synchronized persistent storage across **SQLite** (`backend/data/eios.db`, which also holds the **BM25** lexical index) and **ChromaDB** (`backend/data/chroma`), with automatic startup reconciliation (`storage_reconciler.py`).

2. **Multi-Question Assessments & Automated Exam/Rubric Parsing**
   - Supports both single-question and multi-question exams with weighted rubric criteria and document scoping (`ALL` or selected reference IDs).
   - Includes an automated document parser (`POST /assessments/parse-document`) that extracts questions, model answers, and rubric tables from uploaded exam or marking-scheme files to auto-fill the UI.

3. **Structured Table Linearization & 3-Stage Answer Segmentation**
   - **Table Linearizer (`table_linearizer.py`)**: Extracts 2D grids from PDFs (`pdfplumber` / `PyMuPDF`), DOCX (`python-docx`), and Markdown pipe tables, converting rows into declarative propositions binding column headers to cell values with canonical mathematical/superscript normalization.
   - **3-Stage Multi-Question Segmenter (`answer_segmenter.py`)**: Routes student responses across exam questions via (1) explicit structural anchors (`Q1`, `Question 2`, `Part A`), (2) dense embedding + token-overlap semantic paragraph routing for unlabeled essays, and (3) empty-slice isolation for skipped questions.

4. **Hybrid RAG Evidence Selection Pipeline**
   - Combines **Dense Semantic Retrieval** (`ChromaDB` + `all-MiniLM-L6-v2`) and **Lexical Retrieval** (`BM25Okapi`) via **Reciprocal Rank Fusion (`RRF_K = 60`)**, followed by **Cross-Encoder Reranking** (`cross-encoder/ms-marco-MiniLM-L-6-v2`) to surface verified document citations with page numbers and snippets.

5. **Criterion-Level Deterministic Grading Engine**
   - Evaluates each rubric criterion using atomic clause decomposition, multi-sentence candidate synthesis, fuzzy semantic similarity, **Bidirectional NLI verification** (`cross-encoder/nli-deberta-v3-small`), structured table attribute-value conflict checks, **Shannon entropy** information density, and **UCE (Understanding, Clarity, Expression)** cognitive signals.
   - Automatically flags contradictory or ungrounded assertions (`NEEDS REVIEW`) while guaranteeing `0.00` marks on off-topic, skipped, or logically inverted answers.
   - Grades **mathematical answers by equivalence**, not wording (see [Mathematical answers](#mathematical-answers)).

6. **Hybrid Evidence-Grounded Feedback & Asynchronous ZIP Batch Grading**
   - Generates grounded explanations via local **Ollama** (`llama3.2:latest`) in `hybrid` mode (invoking the LLM on partial or contradictory criteria while using deterministic templates for full-credit and skipped criteria, guarded by an anti-hallucination consistency check).
   - Supports background `.zip` batch evaluation (up to 50 files / 50 MB with path-traversal protection), live progress tracking, and downloadable criterion-by-criterion **CSV gradebook reports**.

7. **Connect your school (optional): Google Classroom and Microsoft Teams**
   - A teacher signs in once from **Connect your school**, then picks a class and an assignment under **Grade answers → From Classroom / Teams**. Satyank downloads the turned-in PDF, Word and text files (Google Docs are exported as Word) and grades them as an ordinary batch, so progress, results and the CSV work as for a ZIP.
   - **Send grades** writes the percentage scored, scaled to the assignment's points, back as Classroom draft grades or Teams points. Answers marked Needs review are held back unless the teacher includes them. Google allows draft grades only on coursework created by the same Google Cloud project; for assignments made in Classroom the CSV is the way back.
   - A later import skips submissions already imported and unchanged since. Nothing happens until a teacher signs in, and **Disconnect** removes the sign-in.
   - Sign-in is OAuth 2.0 with PKCE through the backend's loopback address. Refresh tokens are kept in the operating system's credential store (`keyring`), never in SQLite. Set `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` (an OAuth client of type *Desktop app*) and `MICROSOFT_CLIENT_ID` (a public client with redirect URI `http://localhost/connections/teams/callback`) in `.env`, or let a school enter its own app on the connector page. Google's `drive.readonly` is a restricted scope: until the app passes Google's verification, sign-in shows an "unverified app" warning, unless the school's admin marks the app as trusted. Teams needs a Microsoft 365 Education tenant and an admin's one-time approval.

### Mathematical answers

A correct answer can be written in many ways, so rubric statements that hold an equation, an expression or a number with a decimal point or a unit are graded by **mathematical equivalence** (sympy), not by NLI. Prose statements in the same criterion still go through NLI.

| Reference | Accepted student answers |
|---|---|
| `y = mx + c` | `y = ax + b`, `f(x) = ax + b`, `y - c = mx`, `2y = 2mx + 2c`, `y = k(x - h)` |
| `(x+1)^2` | `x^2 + 2x + 1` |
| `\frac{x}{2}` (LaTeX) | `0.5x`, `x/2` |
| `2.5 m` | `250 cm`, `2.50 m` |
| `1/3`, `pi` | `0.333`, `3.14` (rounded to at least 3 significant figures) |

- **Symbol names.** A student may rename a constant only when the question, the rubric or a retrieved reference passage declares it one ("where m is the gradient and c is the y-intercept", "u is the initial velocity"), or when the reference is a textbook general form in `x` and `y` with conventional constant letters (`y = mx + c`, `y = ax^2 + bx + c`). Other symbols keep their meaning, so `F = mv` is not accepted for `F = ma`. A specific answer (`y = 2x + 3`) must match by value. A letter the reference already uses keeps its meaning: `v = a + ut` is not accepted for `v = u + at`.
- **The final answer counts.** When one sentence gives several answers to the same unknown, the last is marked: `x = 2 or x = 3.5 or x = 7` does not earn the marks for `x = 3.5`, but `x = 7, no wait, x = 3.5` does. A list of values is read the same way: "3.2, 3.5, 3.8 or 4.1" is marked as 4.1. An example in a later sentence ("For example y = 2x + 1") or another quantity ("a 0.5 m offset") is not a competing answer. Different answers to the same unknown on separate lines (`x = 2.` / `x = 3.5.` / `x = 7.`) keep the credit of the matching one, but the submission is flagged for teacher review, and the trace lists the other answers.
- **Rounding.** A reference written to 3 or more significant figures (`3.14`, `2.50`) may itself be rounded, so any answer within half a unit of its last digit is accepted. A shorter one (`3.5`, `0.5`) is taken as exact: `3.54` is not accepted for `3.5`. A student may also round an exact reference to 3 or more significant figures. A "give your answer to 2 s.f." or "2 d.p." instruction in the question or rubric takes precedence, with halves rounded up as taught (0.125 → 0.13). `MATH_REL_TOLERANCE` (default `0.001`) is the floor.
- **Units.** Values are compared in SI, so `250 cm` matches `2.5 m`. The right value without the expected unit earns half the statement's credit.
- **No match.** A non-equivalent attempt at the same unknown (`y = x^2` for `y = mx + c`) earns nothing for that statement, with no contradiction penalty. Math the parser can't read (such as "y equals m times x plus c") goes to NLI as before, even when unrelated math (`E = mc^2`) or stray whole numbers ("in 1990") appear elsewhere in the answer. When math decides nothing for a criterion, a rubric statement that is only math ("States y = mx + c") is dropped, as it was before math checking, so a formula written in words is not marked down for it. When math decides some statements, the others go to NLI: "States x = 2. States y = 3." answered with only `x = 2` is not complete.
- **Notation.** A one-letter unit needs a space (`5 h`, `2 m`). Written without one, `5h` and `2m` are algebra, while compound units such as `9.8m/s` and `250cm` may be glued on. `(2,100)` stays a coordinate pair; `1,000,000` is one number. Numbered subscripts (`x_1`) are read as `x1`. A label is one letter: in "Area = 12 cm^2" the word is not a label.
- **Domains.** Forms that agree only for positive values (`2sqrt(x^2)` for `2x`) are rejected. The textbook log laws (`2log x` for `log x^2`) are accepted, since they agree wherever both sides are real.
- **Per criterion.** Each criterion has an `answer_type`, set in the assessment editor as "Marked as":
  - `auto` (the default) grades a rubric statement mathematically when its math is the point of it ("States that y = mx + c"). An explanation that only quotes a formula ("acceleration is directly proportional to net force… F = ma") stays with NLI. A number without a label ("Notes that GDP grew by 3.2%") is compared only with numbers in a student sentence that also uses the statement's words (GDP, grew). "Unemployment fell to 3.2%" is left to NLI.
  - A criterion asking for "the correct final answer", "the value of" or a calculation, with no explanation of its own, is checked against its own part of the model answer. That part is a symbol the criterion names ("the value of x"), a symbol whose declared role it names ("Calculates the gradient" with "m is the gradient"), or the model-answer sentence sharing most words with it. Failing those, the last line is used, but only when no other criterion of the question would also claim it, judged by that criterion's own answer type; otherwise NLI grades the criterion.
  - `math` forces equivalence grading, taking the final answer from the model answer when the rubric names none.
  - `prose` turns it off.
- **Trace.** Every result carries `math_checks` (what was compared, how, any mapping from the student's symbols to the reference's, and any conflicting answers), which the results view shows under the criterion. `provenance.math_engine` records the sympy version.
- **Safety and determinism.** Student text is checked against a whitelist and parsed without Python builtins. Exponent towers, huge powers and computed exponents (`9^(30*30*30)`) are refused before anything is evaluated. Parameter families are solved by bounded substitution, never by open-ended `solve`, and equivalence is decided by seeded numeric sampling rather than open-ended simplification. The LLM is not involved. `MATH_EQUIVALENCE_ENABLED=false` turns the feature off and restores the previous grading exactly, including how rubric statements are extracted.

---

## Project Structure

```text
Satyank/
├── backend/
│   ├── app/
│   │   ├── main.py                  # FastAPI application, CORS & startup lifecycle
│   │   ├── config.py                # Centralized Pydantic settings & model configuration
│   │   ├── database.py              # SQLite connections; init_db applies pending migrations
│   │   ├── migrations.py            # Numbered schema migrations (recorded in schema_migrations)
│   │   ├── models.py                # Request/response Pydantic schemas
│   │   ├── routers/
│   │   │   ├── health.py            # System health, model & Ollama readiness checks
│   │   │   ├── documents.py         # Reference material upload, status & deletion
│   │   │   ├── assessments.py       # Assessment/rubric CRUD & document auto-parser
│   │   │   ├── grading.py           # Text, file, ZIP batch grading, CSV & audit logs
│   │   │   └── connections.py       # Connect your school: sign-in, classes, import, send grades
│   │   └── services/
│   │       ├── text_extractor.py    # Unified PDF, DOCX & TXT extraction entry point
│   │       ├── table_linearizer.py  # 2D table extraction & propositional linearization
│   │       ├── preprocessor.py      # PII redaction, text normalization & ELC chunking
│   │       ├── vector_store.py      # Persistent ChromaDB dense vector store
│   │       ├── bm25_index.py        # BM25 lexical index stored in SQLite (BM25Okapi scoring)
│   │       ├── retriever.py         # Hybrid retrieval (Dense + BM25 + RRF + Reranker)
│   │       ├── models_loader.py     # Lazy model loading & SHA-256 / NLI caching
│   │       ├── answer_segmenter.py  # 3-stage multi-question student answer segmenter
│   │       ├── assessment_parser.py # Exam & rubric document parser for UI auto-fill
│   │       ├── grading/             # Grading engine: deterministic scoring, NLI & UCE evaluation
│   │       │   ├── engine.py            # GradingEngine: evaluate_criterion, grade_submission, multi-question
│   │       │   ├── propositions.py      # Sentences, propositions, content tokens, candidate windows
│   │       │   ├── polarity.py          # Relatedness, negation/polarity, antonyms, paraphrases
│   │       │   ├── table_attrs.py       # Linearised table rows and attribute conflicts
│   │       │   ├── nli_batch.py         # Batched, cached NLI and per-criterion NLI pairs
│   │       │   ├── proposition_check.py # Per-proposition entailment and citation checks
│   │       │   ├── contradictions.py    # Contradiction checks
│   │       │   ├── scoring.py           # Marks, reason, UCE metrics, excerpt, feedback
│   │       │   ├── math_check.py        # Which rubric statements are graded by mathematical equivalence
│   │       │   └── math_equivalence.py  # Safe sympy parsing, units, rounding and equivalence checks
│   │       ├── grading_engine.py    # Old import path for GradingEngine (kept for compatibility)
│   │       ├── llm_feedback.py      # Local Ollama feedback & consistency guard
│   │       ├── batch_manager.py     # Asynchronous ZIP batch worker & CSV exporter
│   │       ├── school_import.py     # Classroom/Teams answers into a batch; grades back
│   │       ├── connectors/          # Google Classroom & Microsoft Teams (OAuth + PKCE, keyring tokens)
│   │       ├── storage_reconciler.py# Startup repair of ChromaDB / BM25 against SQLite (source of truth)
│   │       ├── grading_records.py   # Persistence of graded submissions (audit history)
│   │       └── lru_cache.py         # Bounded LRU cache used for embedding / NLI / retrieval caches
│   └── data/                        # Local persistent storage (SQLite, Chroma, uploads)
├── frontend/
│   ├── src/
│   │   ├── components/
│   │   │   ├── Navbar.jsx               # Top navigation & live backend/Ollama indicator
│   │   │   ├── ReferenceMaterials.jsx   # Section 1: Institutional Knowledge Base
│   │   │   ├── AssessmentsRubrics.jsx   # Section 2: Assessments & Rubric Builder
│   │   │   ├── GradeSubmissions.jsx     # Section 3: Single & ZIP Batch Evaluation
│   │   │   └── ResultsReview.jsx        # Section 4: Criterion Breakdown & Audit Logs
│   │   ├── api.js                   # Typed REST API client
│   │   ├── App.jsx                  # Application state & workflow routing
│   │   ├── main.jsx                 # React entry point
│   │   └── index.css                # Application styles
│   ├── index.html
│   ├── package.json
│   └── vite.config.js
├── docs/
│   └── Satyank_Architecture.png     # End-to-end system architecture diagram
├── scripts/
│   └── profile_pipeline.py          # Stage-latency profiling (python -m scripts.profile_pipeline)
├── tests/                           # Pytest unit, integration, security & parity suites
├── .env.example                     # Environment configuration template
├── pytest.ini                       # Pytest configuration
├── requirements.txt                 # Python backend dependencies
├── requirements-dev.txt             # Test and lint tools (pytest, ruff)
└── README.md
```

---

## Setup & Local Deployment

### 1. Prerequisites
- **Python 3.10+**
- **Node.js 18+** and **npm**
- **Ollama** installed locally with `llama3.2:latest` pulled:
  ```bash
  ollama pull llama3.2:latest
  ```

### 2. Backend Setup
```bash
# Install Python dependencies
pip install -r requirements.txt

# Optional: copy environment template
cp .env.example .env

# Start the FastAPI server (http://127.0.0.1:8000)
python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload
```

> **Offline / Air-Gapped Mode:** Once the Hugging Face models (`all-MiniLM-L6-v2`, `cross-encoder/ms-marco-MiniLM-L-6-v2`, `cross-encoder/nli-deberta-v3-small`) and Ollama `llama3.2:latest` are cached locally, Satyank runs completely offline with `HF_HUB_OFFLINE=1`.

### 3. Frontend Setup
```bash
cd frontend
npm install

# Start the Vite development server (http://127.0.0.1:5173)
npm run dev
```

The frontend calls the backend at `/api` on its own address, and the Vite server (`npm run dev` and `npm run preview`) forwards those requests to `http://127.0.0.1:8000`. To use a backend somewhere else, set `VITE_API_BASE` before building, for example `VITE_API_BASE=http://127.0.0.1:8000/api`. Every backend route is available both with and without the `/api` prefix.

### 4. Desktop App
Satyank can also run as a desktop window instead of two servers and a browser tab. The window runs the backend in the same process and shows the built frontend in the system web view (Edge WebView2 on Windows).

```bash
pip install -r requirements-desktop.txt

# Build the interface once, and again after every frontend change
npm --prefix frontend run build

python -m backend.desktop
```

The window opens at 1280 × 800 and can't be made smaller than 960 × 600 of page space; the layout adapts to any size above that. On Windows, Satyank's top bar is the window's title bar, with its own minimize, maximize and close buttons; drag its empty space to move the window. Closing the window stops the backend. It uses port 8000 like the development server, so stop `uvicorn` first; if the port is taken, the window says so instead of starting a second backend on the same data.

---

## Core API Endpoints

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/health` | Returns backend, embedding/reranker/NLI model, storage, and Ollama status |
| `POST` | `/documents/upload` | Uploads and indexes a reference `.pdf`, `.docx`, or `.txt` file |
| `POST` | `/assessments/parse-document` | Parses an uploaded exam/rubric document into structured questions and criteria |
| `POST` | `/assessments` | Creates a single- or multi-question assessment with weighted rubric criteria |
| `POST` | `/grading/grade-text` | Grades a pasted student text submission and persists an audit record |
| `POST` | `/grading/grade-file` | Grades a single `.pdf`, `.docx`, or `.txt` student submission |
| `POST` | `/grading/batch-zip` | Starts an asynchronous batch grading job from a `.zip` archive |
| `GET` | `/grading/batch/{batch_id}/csv` | Exports criterion-by-criterion batch grading results as a `.csv` report |
| `GET` | `/grading/records` | Retrieves persisted grading audit records with provenance and citations (all, or a page with `limit`/`offset`) |
| `GET` | `/grading/records/summary` | One page of the grading history (scores and metadata only) with the total count |
| `GET` | `/grading/records/{record_id}` | One full grading record with breakdown, citations and provenance |
| `GET` | `/connections` | Status of the Google Classroom and Microsoft Teams connections |
| `POST` | `/connections/{provider}/start` | Starts the browser sign-in (`classroom` or `teams`) |
| `POST` | `/connections/{provider}/import` | Imports an assignment's turned-in answers as a batch |
| `POST` | `/connections/batches/{batch_id}/send-grades` | Sends an imported batch's grades back to Classroom or Teams |

---

## Running Automated Tests

```bash
# Test and lint tools (pytest, pytest-asyncio, pytest-timeout, ruff) on top of the runtime dependencies
pip install -r requirements-dev.txt

# Lint
ruff check .

# Run the full test suite
pytest

# Run targeted table, multi-question, and batch tests offline
HF_HUB_OFFLINE=1 pytest tests/test_tables_and_autofill.py tests/test_multi_question.py tests/test_batch_grading.py -v

# Also run the tests that talk to a real local Ollama server
pytest --run-ollama
```

- **Ollama is switched off in tests by default.** Every Ollama call gets a connection error, so the code takes its fallback path and results don't depend on a running server or on LLM output. Tests marked `@pytest.mark.ollama` are skipped unless you pass `--run-ollama` (or set `RUN_OLLAMA_TESTS=1`).
- **Known scoring failures are reported as `xfail`.** A few grading-quality tests expect scores the current engine doesn't produce. They are listed in `KNOWN_SCORING_FAILURES` in `tests/conftest.py`; if one starts passing it shows as `XPASS` and can be removed from the list.
- **Textbook acceptance suite:** `tests/test_mbl_acceptance.py` is skipped unless `EIOS_TEST_TEXTBOOK` points to the reference PDF.

### Refactoring the grading engine safely

`tests/golden_outputs.py` records the complete output of every `GradingEngine.evaluate_criterion` call made by the test suite (marks, reasons, feedback, concept lists, citations and feedback flags) and checks that a refactor reproduces it exactly:

```bash
EIOS_GOLDEN=record pytest -p no:cacheprovider   # before changing the code
EIOS_GOLDEN=verify pytest -p no:cacheprovider   # after each change: any difference fails the test that made the call
```

The recording depends on the machine (GPU or CPU arithmetic), so it is kept locally (`tests/.golden_*.json`, ignored by git). Record and verify with the whole suite: a partial run fills the embedding caches differently, and the embeddings can differ in their last bits. Without `EIOS_GOLDEN` the check is off. After an approved scoring change, verify first to see exactly which results changed, then record again.

### Database schema changes

The SQLite schema is versioned. Each change is a numbered migration in `backend/app/migrations.py`, applied once per database at startup in its own transaction and recorded in the `schema_migrations` table. Before applying anything to an existing database, the server writes a backup next to it (`eios.pre-migration-v<N>.<time>.bak`). To change the schema, append a new migration; never edit one that has already been released. The server refuses to start on a database migrated by a newer version of the app. It also refuses one that recorded a different migration under one of its numbers (a branch that used the same number); databases from GitLab's main before migrations 3–5 were renumbered are moved to the new numbers automatically, after a `eios.pre-renumbering.<time>.bak` backup.

### Branches and merge requests

Work happens on GitLab: a branch per change and a merge request into `main`; nobody pushes to `main`. GitHub is a read-only mirror that GitLab updates, so both `main` branches are always the same commit. Run `sh scripts/setup-git.sh` once per clone. The steps are in [CONTRIBUTING.md](CONTRIBUTING.md).

### Continuous integration

GitHub Actions is the project's CI; GitLab CI has the same jobs but runs only on demand:

- **GitHub Actions** (`.github/workflows/tests.yml`): on every push, including the branches GitLab mirrors to GitHub, so every merge request branch is tested. Free with no minute limit while the repository is public.
- **GitLab CI** (`.gitlab-ci.yml`): only when started with "Run pipeline" in the GitLab web UI. GitLab's free instance runners need credit card validation for this account, and without it every pipeline is rejected at creation, so pushes and merge requests create no pipeline. The file's header says how to turn push pipelines back on.

CI installs CPU-only PyTorch and caches the Hugging Face models between runs.