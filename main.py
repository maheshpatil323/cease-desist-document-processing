# =============================================================================
# Cease & Desist Document Processing System
# LangChain / LangGraph Multi-Agent Framework
# =============================================================================

import os
import sys
import sqlite3
import csv
import json
from datetime import datetime
from pathlib import Path
from typing import TypedDict, Literal, Optional

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from dotenv import load_dotenv
from pypdf import PdfReader
from langchain_groq import ChatGroq
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import tool
from langgraph.graph import StateGraph, END
from langgraph.checkpoint.memory import MemorySaver

load_dotenv()

# =============================================================================
# CONFIG
# =============================================================================

BASE_DIR  = Path(__file__).parent
PDF_DIRS  = [BASE_DIR / "data" / "pdfs", BASE_DIR / "Sample Docs"]
DB_PATH   = BASE_DIR / "cease_desist.db"
ARCHIVE   = BASE_DIR / "archive.csv"
AUDIT_LOG = BASE_DIR / "audit.log"

LLM = ChatGroq(
    model="llama-3.3-70b-versatile",
    api_key=os.getenv("GROQ_API_KEY"),
    temperature=0,
)

# =============================================================================
# DATABASE SETUP
# =============================================================================

def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS cease_requests (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            received_at TEXT,
            doc_name    TEXT,
            details     TEXT
        )
    """)
    conn.commit()
    conn.close()

init_db()

# =============================================================================
# GRAPH STATE
# =============================================================================

class DocState(TypedDict):
    doc_name:       str
    doc_text:       str
    classification: Optional[Literal["Cease", "Uncertain", "Irrelevant"]]
    explanation:    Optional[str]
    hitl_decision:  Optional[Literal["Cease", "Irrelevant"]]
    details:        Optional[str]
    audit_entries:  list[str]

# =============================================================================
# TOOLS
# =============================================================================

@tool
def load_pdf(path: str) -> str:
    """Load and extract text from a PDF file."""
    reader = PdfReader(path)
    pages_text = [page.extract_text() or "" for page in reader.pages]
    text = "\n".join(pages_text).strip()
    if not text:
        return f"[SCANNED IMAGE PDF - no text layer detected. File: {Path(path).name}]"
    return text

@tool
def save_to_database(doc_name: str, details: str) -> str:
    """Save a Cease request to the SQLite database."""
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "INSERT INTO cease_requests (received_at, doc_name, details) VALUES (?,?,?)",
        (datetime.now().isoformat(), doc_name, details),
    )
    conn.commit()
    conn.close()
    return f"Saved '{doc_name}' to database."

@tool
def archive_document(doc_name: str) -> str:
    """Archive an irrelevant document to the flat CSV file."""
    write_header = not ARCHIVE.exists()
    with open(ARCHIVE, "a", newline="") as f:
        w = csv.writer(f)
        if write_header:
            w.writerow(["received_at", "doc_name"])
        w.writerow([datetime.now().isoformat(), doc_name])
    return f"Archived '{doc_name}' to {ARCHIVE.name}."

@tool
def query_database(doc_name: str = "") -> str:
    """Query cease_requests database. Pass doc_name to filter, or empty string for all records."""
    conn = sqlite3.connect(DB_PATH)
    if doc_name:
        rows = conn.execute(
            "SELECT id, received_at, doc_name, details FROM cease_requests WHERE doc_name=?",
            (doc_name,)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT id, received_at, doc_name, details FROM cease_requests"
        ).fetchall()
    conn.close()
    if not rows:
        return "No records found."
    return json.dumps([{"id": r[0], "received_at": r[1], "doc_name": r[2], "details": r[3]} for r in rows])


@tool
def write_audit(doc_name: str, classification: str, explanation: str, action: str) -> str:
    """Write an audit log entry."""
    entry = (
        f"[{datetime.now().isoformat()}] "
        f"DOC={doc_name} | CLASS={classification} | ACTION={action} | {explanation}"
    )
    with open(AUDIT_LOG, "a", encoding="utf-8") as f:
        f.write(entry + "\n")
    return entry

# =============================================================================
# AGENT NODES
# =============================================================================

def classification_agent(state: DocState) -> DocState:
    """Classify the document as Cease, Uncertain, or Irrelevant."""
    if state.get("classification"):
        print(f"  [Classifier] {state['doc_name']} -> {state['classification']} (pre-classified)")
        return state

    system = SystemMessage(content="""You are a multilingual legal document classifier.
The document may be written in any language (English, Spanish, French, etc.).
Classify the document into exactly one of:
- "Cease"      : A valid Cease & Desist request asking to stop communication
- "Uncertain"  : Possibly a cease request but unclear; needs human review
- "Irrelevant" : Not a cease & desist request at all

Respond ONLY with valid JSON:
{"classification": "<Cease|Uncertain|Irrelevant>", "explanation": "<brief reason in English>", "details": "<key extracted info as plain text>"}
""")
    human = HumanMessage(content=f"Document name: {state['doc_name']}\n\n{state['doc_text'][:4000]}")
    response = LLM.invoke([system, human])

    try:
        raw = response.content.strip()
        # Strip markdown code fences if present
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
        data = json.loads(raw.strip())
    except Exception:
        content = response.content
        if "Cease" in content and "Uncertain" not in content:
            data = {"classification": "Cease", "explanation": content[:200], "details": ""}
        elif "Uncertain" in content:
            data = {"classification": "Uncertain", "explanation": content[:200], "details": ""}
        else:
            data = {"classification": "Irrelevant", "explanation": content[:200], "details": ""}

    print(f"  [Classifier] {state['doc_name']} -> {data['classification']}")
    details = data.get("details", "")
    if not isinstance(details, str):
        details = json.dumps(details)
    return {
        **state,
        "classification": data.get("classification", "Uncertain"),
        "explanation":    data.get("explanation", ""),
        "details":        details,
    }


def database_agent(state: DocState) -> DocState:
    """Store Cease request in the database."""
    details = state["details"] or ""
    if not isinstance(details, str):
        details = json.dumps(details)
    result = save_to_database.invoke({"doc_name": state["doc_name"], "details": details})
    print(f"  [DB Agent] {result}")
    return {**state, "audit_entries": state["audit_entries"] + [result]}


def archiving_agent(state: DocState) -> DocState:
    """Archive irrelevant document to flat file."""
    result = archive_document.invoke({"doc_name": state["doc_name"]})
    print(f"  [Archive Agent] {result}")
    return {**state, "audit_entries": state["audit_entries"] + [result]}


def hitl_agent(state: DocState) -> DocState:
    """Human-in-the-Loop: ask human to review uncertain documents."""
    print(f"\n  [HITL] Document '{state['doc_name']}' needs human review.")
    print(f"  Reason : {state['explanation']}")
    print(f"  Snippet: {state['doc_text'][:400]}\n")

    while True:
        decision = input("  Human decision - enter 'cease', 'irrelevant', or 'skip': ").strip().lower()
        if decision in ("cease", "irrelevant", "skip"):
            break
        print("  Invalid. Please enter 'cease', 'irrelevant', or 'skip'.")

    if decision == "skip":
        print("  [HITL] Skipped.")
        return {**state, "hitl_decision": None}

    chosen = "Cease" if decision == "cease" else "Irrelevant"
    print(f"  [HITL] Human decided: {chosen}")
    return {**state, "hitl_decision": chosen, "classification": chosen}


def audit_agent(state: DocState) -> DocState:
    """Write final audit log entry."""
    hitl = state.get("hitl_decision")
    action = ("HITL-" + hitl) if hitl else state["classification"]
    entry = write_audit.invoke({
        "doc_name":       state["doc_name"],
        "classification": state["classification"],
        "explanation":    state["explanation"] or "",
        "action":         action,
    })
    print(f"  [Audit] logged.")
    return {**state, "audit_entries": state["audit_entries"] + [entry]}

# =============================================================================
# ROUTING
# =============================================================================

def route_after_classification(state: DocState) -> str:
    c = state["classification"]
    if c == "Cease":
        return "database"
    if c == "Irrelevant":
        return "archive"
    return "hitl"


def route_after_hitl(state: DocState) -> str:
    d = state.get("hitl_decision")
    if d == "Cease":
        return "database"
    if d == "Irrelevant":
        return "archive"
    return "audit"

# =============================================================================
# BUILD GRAPH
# =============================================================================

def build_graph():
    g = StateGraph(DocState)

    g.add_node("classify", classification_agent)
    g.add_node("database", database_agent)
    g.add_node("archive",  archiving_agent)
    g.add_node("hitl",     hitl_agent)
    g.add_node("audit",    audit_agent)

    g.set_entry_point("classify")

    g.add_conditional_edges("classify", route_after_classification, {
        "database": "database",
        "archive":  "archive",
        "hitl":     "hitl",
    })
    g.add_conditional_edges("hitl", route_after_hitl, {
        "database": "database",
        "archive":  "archive",
        "audit":    "audit",
    })
    g.add_edge("database", "audit")
    g.add_edge("archive",  "audit")
    g.add_edge("audit",    END)

    return g.compile(checkpointer=MemorySaver())

# =============================================================================
# DOCUMENT LOADER & PROCESSOR
# =============================================================================

def collect_pdfs() -> list[Path]:
    seen, pdfs = set(), []
    for d in PDF_DIRS:
        if d.exists():
            for p in sorted(d.glob("*.pdf")):
                if p.name not in seen:
                    seen.add(p.name)
                    pdfs.append(p)
    return pdfs


def process_document(graph, pdf_path: Path, thread_id: str):
    print(f"\n{'='*60}")
    print(f"Processing: {pdf_path.name}")
    print(f"{'='*60}")

    text = load_pdf.invoke({"path": str(pdf_path)})

    is_scanned = text.startswith("[SCANNED IMAGE PDF")
    if is_scanned:
        print(f"  [Loader] Scanned image PDF - auto-classifying as Irrelevant.")

    initial_state: DocState = {
        "doc_name":       pdf_path.name,
        "doc_text":       text,
        "classification": "Irrelevant" if is_scanned else None,
        "explanation":    "Scanned image PDF with no extractable text" if is_scanned else None,
        "hitl_decision":  None,
        "details":        None,
        "audit_entries":  [],
    }

    config = {"configurable": {"thread_id": thread_id}}
    final  = graph.invoke(initial_state, config=config)
    print(f"  Done -> {final['classification']}")

# =============================================================================
# MAIN
# =============================================================================

def main():
    print("Cease & Desist Document Processing System")
    print("LangChain / LangGraph | Groq LLM | LangSmith Tracing")
    print("=" * 60)

    graph = build_graph()
    pdfs  = collect_pdfs()

    if not pdfs:
        print("No PDF files found in data/pdfs or Sample Docs.")
        return

    print(f"Found {len(pdfs)} unique PDF(s) to process.\n")

    for i, pdf in enumerate(pdfs):
        process_document(graph, pdf, thread_id=f"doc-{i}")

    print("\n" + "=" * 60)
    print("All documents processed.")
    print(f"  Database : {DB_PATH}")
    print(f"  Archive  : {ARCHIVE}")
    print(f"  Audit Log: {AUDIT_LOG}")

    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute("SELECT COUNT(*) FROM cease_requests").fetchone()[0]
    conn.close()
    print(f"  Cease requests stored in DB: {rows}")


if __name__ == "__main__":
    main()
