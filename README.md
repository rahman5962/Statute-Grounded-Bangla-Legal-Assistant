# Statute-Grounded Bangla Legal Assistant

FastAPI service and web interface for searching Bangladesh labour, consumer-rights,
and cyber statutes.

## Run the API

Install the project dependencies and start the application from the repository root:

```bash
python -m pip install -r requirements.txt
uvicorn main:app --host 127.0.0.1 --port 8000
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000) for the search page or
[http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs) for the API reference.
The ChromaDB collection and embedding model are loaded on the first search request,
not during server startup. If the statute index is missing, incomplete, or differs
from the checked-in law text, the index is rebuilt and verified on that request.
The initial search may take longer while the embedding model loads and vectors are
created. To restrict browser origins, set `CORS_ORIGINS` to a comma-separated
list of allowed origins before starting Uvicorn.

The API includes registration and login, domain-filtered statute search, Bengali
complaint/notice drafts, audit-log JSON/CSV export, and user-scoped bookmarks.
Statute search maps common Bangla and English wording to section-title anchors
for supported labour, consumer, and cyber topics. A matched topic must still
match the retrieved statute title; if the indexed law does not clearly support
the question, the API abstains instead of treating a weak embedding match as an
answer. If a question clearly belongs to a different supported legal domain
than the selected one, the search is routed to that domain and the UI updates
the selection; ambiguous or unsupported questions still abstain. This is a
statute-retrieval aid, not a guarantee that every legal question or wording is
covered.

Successful searches show a **Case Analysis** category based on the primary
retrieved provision, such as wage claims, consumer complaints, or criminal
offences and penalties. This is a topic classification, not a determination
that a particular person has committed an offence or that a case will succeed.

## Retrieval test questions

[`tests/data/legal_question_test_set.json`](./tests/data/legal_question_test_set.json)
contains 60 Bangla prompts (20 per supported legal domain) with expected status
and core section citations. It uses the UI's default Top 3 setting; select the
matching domain before testing. The required sections are the citations that
should appear; other sections may also be returned. This set checks retrieval
coverage and does not guarantee a complete legal answer.

## PDF-based legal analysis

The chat's **PDF দিয়ে প্রশ্ন করুন** action accepts up to five PDFs per
conversation (20 MB and 100 pages per file). Uploads are validated and read
page by page. Page-aware chunks and embeddings are kept in a separate ChromaDB
collection; the original PDFs are stored in the ignored
`backend/data/user_documents/` directory, while SQLite stores document metadata.
Documents are scoped to the logged-in user and conversation, and can be removed
from the **আমার PDF** panel.

Uploaded PDFs remain visible in the conversation with their filename, size, and
processing status. Select one or more attachment cards (or select all) to set
the composer context; each question and retry stores the exact document IDs and
filename snapshots used for that turn in the browser's conversation history.
PDF citations show the source filename and page and open the stored PDF at that
page when the browser supports inline PDF viewing. Removing a PDF removes it
from future selections and retrieval; its label remains on earlier messages.

With **PDF-এর তথ্যকে নির্বাচিত আইনের সঙ্গে মিলিয়ে বিশ্লেষণ করুন** enabled, ask
about an uploaded incident, complaint, or evidence PDF to retrieve page-cited
passages and search the supported labour, consumer-rights, and cyber statutes.
The response includes matching statute citations and a deterministic action
checklist; it abstains when the PDF evidence or applicable provisions are not
clear enough. Turn the option off to ask questions answered only with excerpts
from the PDF. The separate **আইনি PDF উৎস** workflow remains available for
uploading supported statutes.

Answers are grounded in retrieved excerpts and statute text rather than
free-form generated summaries. Supported statute searches and PDF questions
also fetch up to three Google Programmable Search results as supplementary
context. Configure `GOOGLE_SEARCH_API_KEY` and `GOOGLE_SEARCH_ENGINE_ID` in the
server environment to enable it. Only the user's question is sent to Google;
uploaded PDF text stays on this server. Web snippets are unverified and are
shown with links and a warning to confirm legal claims against the official
law or original document. If web search is unconfigured or unavailable, local
statute/PDF retrieval still returns its result together with a visible warning.
Bangla, English, and Banglish legal queries are normalized before statute/PDF retrieval.
`LLM_API_KEY` optionally enables one query-only normalization request; uploaded PDF text is never sent to the LLM.
Without that key, or if the request fails, dictionary normalization is used.
Scanned pages and Bengali pages with a corrupted embedded text layer are OCRed
when Tesseract, Poppler, and the Python
`pytesseract`/`pdf2image` packages are available. Otherwise, the upload reports
that OCR is unavailable instead of treating a scan as successfully read.

## Gemini grounded answers and admin law uploads

The API retrieves statute passages from ChromaDB first, then sends the question
and those passages to Gemini to write a Bangla explanation. It does not ask
Gemini to supply legal facts outside the retrieved evidence. Set
`GEMINI_API_KEY` in `.env` to enable generation; without a key, the retrieved
statute passages still appear. `GEMINI_MODEL` defaults to `gemini-2.0-flash`.

The admin signs in through the regular login form using the credentials in
`.env` (`ADMIN_EMAIL` / `ADMIN_PASSWORD`; defaults are `sabi@gmail.com` and
`123456789`). Successful admin login opens the law-source panel, where the
admin selects a legal domain and uploads a selectable-text PDF. The backend
extracts and chunks the text and upserts it into the selected RAG domain.
Change the default admin password before exposing the service publicly.

Voice input uses the browser's Bengali speech recognition and submits a
recognized question automatically. The browser must support SpeechRecognition
and grant microphone permission; use HTTPS or localhost.
