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

6. **Hybrid Evidence-Grounded Feedback & Asynchronous ZIP Batch Grading**
   - Generates grounded explanations via local **Ollama** (`llama3.2:latest`) in `hybrid` mode (invoking the LLM on partial or contradictory criteria while using deterministic templates for full-credit and skipped criteria, guarded by an anti-hallucination consistency check).
   - Supports background `.zip` batch evaluation (up to 50 files / 50 MB with path-traversal protection), live progress tracking, and downloadable criterion-by-criterion **CSV gradebook reports**.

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
│   │   │   └── grading.py           # Text, file, ZIP batch grading, CSV & audit logs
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
│   │       │   └── scoring.py           # Marks, reason, UCE metrics, excerpt, feedback
│   │       ├── grading_engine.py    # Old import path for GradingEngine (kept for compatibility)
│   │       ├── llm_feedback.py      # Local Ollama feedback & consistency guard
│   │       ├── batch_manager.py     # Asynchronous ZIP batch worker & CSV exporter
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

The SQLite schema is versioned. Each change is a numbered migration in `backend/app/migrations.py`, applied once per database at startup in its own transaction and recorded in the `schema_migrations` table. Before applying anything to an existing database, the server writes a backup next to it (`eios.pre-migration-v<N>.<time>.bak`). To change the schema, append a new migration; never edit one that has already been released. The server refuses to start on a database migrated by a newer version of the app.

### Continuous integration

GitHub Actions is the project's CI; GitLab CI has the same jobs but runs only on demand:

- **GitHub Actions** (`.github/workflows/tests.yml`): on every push and pull request. Free with no minute limit while the repository is public.
- **GitLab CI** (`.gitlab-ci.yml`): only when started with "Run pipeline" in the GitLab web UI. GitLab's free instance runners need credit card validation for this account, and without it every pipeline is rejected at creation, so pushes and merge requests create no pipeline. The file's header says how to turn push pipelines back on.

CI installs CPU-only PyTorch and caches the Hugging Face models between runs.