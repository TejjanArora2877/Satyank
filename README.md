# Satyank: An Explainable RAG-based Grading System

**Satyank** is an on-premise, explainable subjective grading system built with **FastAPI**, **React**, **Hybrid Retrieval-Augmented Generation (RAG)**, **Bidirectional Natural Language Inference (NLI)**, and **Local Ollama LLM feedback**. Designed around the architecture in [`docs/Satyank_Architecture.png`](docs/Satyank_Architecture.png), Satyank evaluates single-question and multi-question student submissions (`.pdf`, `.docx`, `.txt`, pasted text, and `.zip` batches) against teacher-defined rubrics and institutional reference materials while keeping scoring deterministic, auditable, and air-gap compatible.

Satyank also has a **Code** module, a coding assessment platform in the style of LeetCode and HackerRank. Students write, run and submit programs in Satyank's own editor, in 17 languages, and see which tests passed. Teachers write problems and hidden tests, check them against reference solutions, run assignments and timed lab tests, grade code handed in elsewhere, and check for copying. Students also hand in written assignments, which the grading engine above marks unchanged.

Satyank runs in one of two modes from the same code: **Individual**, where a teacher's laptop does all the processing (students can join it over the lab network), and **Enterprise**, where a school, college or company server does all of it and every device is a client.

![Satyank System Architecture](docs/Satyank_Architecture.png)

Guides: [for teachers](docs/teacher-guide.md) · [for students](docs/student-guide.md) · [running a server (Enterprise mode)](docs/enterprise.md)

---

## Key Capabilities

1. **Institutional Knowledge Base & Storage Reconciliation**
   - Ingests textbooks, lecture notes, and past solutions (`.pdf`, `.docx`, `.txt`) with automated **PII detection and redaction** (emails, phone numbers, SSNs, student IDs) and **Epistemic Logical Chunking (ELC)** (~150-word proposition-complete chunks preserving page numbers).
   - **Student answers** are graded as submitted, but the same personal details are redacted in everything kept or sent on: the stored grading record, the API response, batch results and the text sent to the LLM for feedback (`Preprocessor.redact_student_pii`; a student ID must contain a digit, so prose such as "the id uniquely identifies a row" is left alone). Records saved before this change are not rewritten.
   - Maintains synchronized persistent storage across **SQLite** (`eios.db` in the data folder, which also holds the **BM25** lexical index) and **ChromaDB** (`chroma/` there), with automatic startup reconciliation (`storage_reconciler.py`).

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

8. **Code: problems, a sandboxed judge, assignments and timed tests**
   - **Problems** (*Coding problems*): a statement in Markdown with math, tests in groups with points, limits, and a checker. A problem can be one of four kinds:
     - *Standard input*: reads input, prints output.
     - *Function*: LeetCode style, implementing `class Solution`.
     - *SQL*: queries against tables each test sets up, on SQLite.
     - *Web page*: HTML, CSS and JavaScript, or React, graded in a browser.
   - **Tests and checkers**: tests are added by hand or imported from a ZIP (`x.in`/`x.out`, or HackerRank's `input/` and `output/` folders), or their answers are generated from the reference solution. Checkers compare whole tokens (the default) or exact text, lines, floating point within a tolerance, case-insensitively, in any order, as JSON values or as SQL result sets, or with a teacher's own program (testlib-compatible, with partial credit).
   - **Validation gate**: a problem can't be used until its main solution passes every test, each deliberately wrong solution gets the verdict it should, and every input passes the optional validator.
   - **The judge**:
     - Each run uses the operating system's own sandbox: AppContainer with Job Objects on Windows, bubblewrap on Linux, Seatbelt on macOS. Nothing extra is installed on Windows or macOS.
     - Programs have no network and see none of Satyank's files.
     - CPU-time limits are calibrated per language on each computer.
     - Every verdict records how it was reached: the toolchain versions, the limits and the sandbox.
     - Judge failures are retried and never charged to the student.
     - A self-test at startup turns judging off if the sandbox lets anything through.
   - **Languages**: C, C++, Java, Python, JavaScript, TypeScript and SQL; C#, Go, Rust, Kotlin and PHP; Ruby, R and Bash on Linux and macOS; and HTML/CSS/JS and React for web pages. Function problems work in Python, Java, C++, JavaScript, TypeScript, C# and Kotlin. See [Language runtimes](#5-code-judge-and-language-runtimes) for what runs where.
   - **Teaching** (*Classes*, *Assignments*):
     - Rosters come from CSV or from Classroom/Teams, with one-time codes and a printable sign-in sheet.
     - Assignments, coding or written, can be homework with deadlines and late penalties, or timed tests with a countdown, auto-submit, an optional full screen and paste block, and an activity log.
     - Each assignment sets what feedback students see and when grades are released, and has a gradebook with CSV export.
   - **Grade code** handed in outside Satyank: as single files, ZIPs or Classroom/Teams imports, with results, CSV export and sending grades back.
   - **Similarity**: compares submissions token by token, ignoring renamed variables, starter code and boilerplate, and shows the matching lines side by side. It flags pairs for the teacher and never changes a score.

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
│   │   ├── data_folder.py           # Where data is kept, and moving it out of the app's folder
│   │   ├── database.py              # SQLite connections; init_db applies pending migrations
│   │   ├── migrations.py            # Numbered schema migrations (recorded in schema_migrations)
│   │   ├── models.py                # Request/response Pydantic schemas
│   │   ├── routers/
│   │   │   ├── health.py            # System health, model & Ollama readiness checks
│   │   │   ├── documents.py         # Reference material upload, status & deletion
│   │   │   ├── assessments.py       # Assessment/rubric CRUD & document auto-parser
│   │   │   ├── grading.py           # Text, file, ZIP batch grading, CSV & audit logs
│   │   │   ├── connections.py       # Connect your school: sign-in, classes, import, send grades
│   │   │   ├── auth.py, admin.py    # Sign-in (passwords, one-time codes, Google/Microsoft), accounts
│   │   │   ├── classes.py           # Classes and rosters
│   │   │   ├── assignments.py       # Assignments, timed tests, live monitor, gradebook
│   │   │   ├── student.py           # Everything a student does
│   │   │   └── coding*.py           # Problems, judging, code assessments, similarity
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
│   │       ├── auth/                # Passwords (argon2id), sessions, CSRF and host checks, OIDC
│   │       ├── classes.py, rosters.py, assignments.py, attempts.py, student_portal.py
│   │       ├── classroom.py         # Host a classroom: the lab-network listener (Individual mode)
│   │       ├── coding/              # The Code module
│   │       │   ├── store.py, validation.py, packages.py   # Problems, tests, the validation gate, ZIP packages
│   │       │   ├── judge.py, checkers.py, queue.py        # Compile, run, verdicts; checkers; the job queue
│   │       │   ├── sandbox/                               # windows.py, linux.py, macos.py and the self-test
│   │       │   ├── languages/profiles.toml                # How each language compiles and runs
│   │       │   ├── toolchains.py, runtimes.lock.json      # Pinned, checksummed language runtimes
│   │       │   ├── functions.py                           # Function (LeetCode-style) drivers
│   │       │   ├── web.py                                 # Web pages, graded in headless Chromium
│   │       │   └── similarity.py                          # Copy detection
│   │       └── lru_cache.py         # Bounded LRU cache used for embedding / NLI / retrieval caches
│   ├── desktop.py, desktop_pages.py # The desktop window and its first-start pages
│   ├── desktop_client.py            # Its saved choice, and connecting to a school's server
│   ├── desktop_classroom.py, classroom_code.py  # Joining a teacher's classroom
│   └── data/                        # Enterprise's default data folder (Individual: ~/SatyankData)
├── frontend/
│   ├── src/
│   │   ├── components/
│   │   │   ├── Sidebar.jsx              # Staff navigation, theme and account
│   │   │   ├── ReferenceMaterials.jsx   # Reference materials
│   │   │   ├── AssessmentsRubrics.jsx   # Assessments & rubrics
│   │   │   ├── GradeSubmissions.jsx     # Grade answers: single & ZIP batch
│   │   │   ├── ResultsReview.jsx        # Results & review: criterion breakdown & audit logs
│   │   │   └── ui/                      # Shared components (page header, badges, dropzone, ...)
│   │   ├── auth/, admin/, account/      # Sign-in pages, People, Host a classroom, Your account
│   │   ├── teaching/                    # Classes and Assignments
│   │   ├── coding/                      # Coding problems, Grade code, the playground, the editor
│   │   ├── student/                     # The student portal and coding workspace
│   │   ├── web/                         # Web-page builder and live preview (shared with the grader)
│   │   ├── api.js                   # Typed REST API client
│   │   ├── App.jsx                  # Application state & workflow routing
│   │   ├── main.jsx                 # React entry point
│   │   └── index.css                # Application styles
│   ├── index.html
│   ├── package.json
│   └── vite.config.js
├── docs/
│   ├── Satyank_Architecture.png     # End-to-end system architecture diagram
│   ├── teacher-guide.md, student-guide.md
│   └── enterprise.md                # Running Satyank on an organization's server
├── scripts/
│   └── profile_pipeline.py          # Stage-latency profiling (python -m scripts.profile_pipeline)
├── tests/                           # Pytest unit, integration, security & parity suites
│   └── coding/                      # The judge in the real sandbox: languages, drivers, platform
├── .env.example                     # Environment configuration template
├── pytest.ini                       # Pytest configuration
├── requirements.txt                 # Python backend dependencies
├── requirements-desktop.txt         # The desktop app on a teacher's computer
├── requirements-client.txt          # The desktop app for students, or with a school's server
├── requirements-dev.txt             # Test and lint tools (pytest, ruff)
└── README.md
```

---

## Setup & Local Deployment

### 1. Prerequisites
- **Python 3.12 or later** (CI uses 3.13)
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

On first start the app asks which Satyank you use:

| Choice | What happens on this computer |
|---|---|
| **Individual**, teacher | The backend runs here and keeps its data here |
| **Individual**, student | Joins the classroom a teacher hosts, with the address and code on the teacher's screen |
| **School** | Shows the school's server |

A computer used only by students, or only with a school's server, needs just `pip install -r requirements-client.txt` and `python -m backend.desktop`: no models and no interface build. `python -m backend.desktop --choose` asks again.

**Data folder.** In Individual mode, data is kept in `SatyankData` in your home folder, so replacing the app's folder doesn't touch it. Earlier versions kept it in `backend/data`; the desktop app copies it over the first time it starts, checks the copy, and leaves the old folder as it was. If your data is in another copy of Satyank, run `python -m backend.manage move-data --from <that folder>` before opening the new one. To keep data somewhere else, set `DATA_DIR` in `.env`.

The window opens at 1280 × 800 and can't be made smaller than 960 × 600 of page space; the layout adapts to any size above that. On Windows, Satyank's top bar is the window's title bar, with its own minimize, maximize and close buttons; drag its empty space to move the window. Closing the window stops the backend. It uses port 8000 like the development server, so stop `uvicorn` first; if the port is taken, the window says so instead of starting a second backend on the same data.

---

### 5. Code judge and language runtimes

The judge never runs code with Satyank's own Python, or with whatever happens to be on `PATH`. It uses pinned builds listed in `backend/app/services/coding/runtimes.lock.json`, each checked against its checksum before it is unpacked:

```bash
python -m backend.manage runtimes list               # what is installed, what can be, and why not
python -m backend.manage runtimes install            # every runtime this platform offers
python -m backend.manage runtimes install go rust    # or only some
python -m backend.manage sandbox-selftest            # check that the sandbox blocks what it must
```

For an air-gapped computer, download the archives named in the lock file on another machine, then run `runtimes install --from <folder>`.

| Languages | Windows | Linux | macOS |
|---|---|---|---|
| C, C++ | Pinned GCC (WinLibs) | System GCC 12 or later (`build-essential`) | Apple clang (`xcode-select --install`) |
| Java, Python, JavaScript, TypeScript, SQL, C#, Go, Kotlin | Pinned builds | Pinned builds | Pinned builds |
| Rust | Pinned build | Pinned build, linked with the system GCC | Pinned build, linked with Apple clang |
| PHP | Pinned build | The system's PHP 8.1 or later (`php-cli`) | Homebrew's `php` |
| Ruby, R, Bash | Not offered | The system's (`ruby`, `r-base-core`, `bash`) | Homebrew's `ruby` and `r`; the system's or Homebrew's `bash` |
| HTML/CSS/JS, React | Headless Chromium through Playwright | same | same |

- **Not offered on Windows:**
  - **Ruby**: inside the sandbox it can't load its own standard library.
  - **R**: it ships only as an installer.
  - **Bash**: no Windows build.

  `runtimes list` and the language menus say so.
- **Linux** needs `bubblewrap`. For exact memory and CPU accounting, run Satyank with its own cgroup v2 subtree (`Delegate=yes`, see [docs/enterprise.md](docs/enterprise.md)). Without one it uses rlimits and a watchdog ("basic mode").
- **Web pages** need Playwright's Chromium and the page builder:

  ```bash
  python -m playwright install chromium
  npm --prefix frontend run build
  ```

  The build writes `frontend/dist/web/`, the same builder the student's live preview uses.

### 6. Accounts and the two modes

- **Individual mode** (the default, `SATYANK_MODE=individual`): the roles are teacher and student. The desktop app signs the teacher whose computer it is in automatically, and that teacher manages everything on it. With `npm run dev`, get a sign-in link with `python -m backend.manage signin-link --dev`. *Host a classroom* lets students on the same network join from their app while the app runs; see [docs/enterprise.md](docs/enterprise.md#hosting-a-classroom-individual-mode).
- **Enterprise mode** (`SATYANK_MODE=enterprise`, called **School** in the app) has admins, teachers and students: `python -m backend.server` runs headless with HTTPS, roster sign-in and the organization's Google or Microsoft sign-in. The first admin comes from `python -m backend.manage create-admin <username>`. The full setup is in [docs/enterprise.md](docs/enterprise.md).
- Other commands:

  | Command | What it does |
  |---|---|
  | `python -m backend.manage users` | Lists accounts |
  | `python -m backend.manage issue-code <username>` | Lets an account set a new password |
  | `python -m backend.manage backup` | Copies the database and stored files while Satyank runs |
  | `python -m backend.manage move-data` | Copies an earlier version's data to the data folder |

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
| `POST` | `/auth/login`, `/auth/redeem`, `/auth/logout` | Signs in with a password, sets one with a one-time code, signs out |
| `GET` | `/auth/me` | The signed-in account |
| `GET`, `POST` | `/admin/users` | Lists or adds accounts (a school's admins only) |
| `GET`, `POST` | `/classes`, `/classes/{class_id}/roster` | Classes and their rosters (CSV or Classroom/Teams) |
| `GET`, `POST` | `/assignments` | Coding and written assignments |
| `GET` | `/assignments/{assignment_id}/gradebook.csv` | An assignment's gradebook |
| `GET` | `/coding/languages` | Every language, whether it can run here, and why not |
| `GET`, `POST` | `/coding/problems` | The problem bank |
| `POST` | `/coding/problems/{problem_id}/validate` | Runs the validation gate (reference and wrong solutions, validator) |
| `POST` | `/coding/problems/{problem_id}/run`, `/submit` | A teacher's run on the samples or own input; a submission against every test |
| `GET` | `/coding/judgments/{judgment_id}` | A verdict, test by test, with its provenance |
| `POST` | `/coding/runs` | The playground: any program with your own input |
| `POST` | `/coding/assessments/{assessment_id}/grade` | Grades code handed in as files or a ZIP |
| `GET`, `POST` | `/coding/similarity` | Similarity reports for a problem's submissions |
| `GET` | `/student/assignments` | A student's assignments |
| `POST` | `/student/assignments/{assignment_id}/problems/{problem_id}/run`, `/submit` | A student's run and submission |
| `POST` | `/student/assignments/{assignment_id}/written` | Hands in a written answer |

Every route except `/health`, the sign-in routes and the school sign-in callback needs a signed-in account. A request that changes something also needs the `X-Satyank-Request: 1` header and a same-origin `Origin`. FastAPI's interactive list of every route is at `/docs`.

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
- **Code judge tests** (`tests/coding`) run programs in the real sandbox. Run them without loading the grading models: `pytest tests/coding --confcutdir=tests/coding`.
  - Tests skip where the sandbox or a runtime is missing. `SATYANK_REQUIRE_SANDBOX=1`, set in CI, makes a missing sandbox or Tier 1 runtime fail instead.
  - `SATYANK_REQUIRE_LANGS=go,rust,...` does the same for the Tier 2 languages named.
  - The web-page tests also need Chromium (see [Language runtimes](#5-code-judge-and-language-runtimes)).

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

CI installs CPU-only PyTorch and caches the Hugging Face models between runs. A separate `code-judge` job runs `tests/coding` in each operating system's real sandbox (Ubuntu, Windows and macOS), with the language runtimes cached by the lock file's hash.