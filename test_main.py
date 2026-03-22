# =============================================================================
# test_main.py  -  Test Suite for Cease & Desist Document Processing System
# Covers: Tools, Agents, HITL, DB, Archive, Audit, Multilingual, Edge Cases
# =============================================================================

import os
import sys
import json
import sqlite3
import csv
import tempfile
import shutil
from pathlib import Path
from unittest.mock import patch, MagicMock

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).parent))
import main

# =============================================================================
# TEST PDF FACTORY  (uses reportlab to create real text-layer PDFs)
# =============================================================================

def make_text_pdf(path: Path, text: str):
    from reportlab.pdfgen import canvas
    c = canvas.Canvas(str(path))
    y = 750
    for line in text.splitlines():
        c.drawString(50, y, line)
        y -= 20
    c.save()


TEST_DOCS_DIR = Path(__file__).parent / "data" / "test_docs"
TEST_DOCS_DIR.mkdir(parents=True, exist_ok=True)

CEASE_EN_PDF    = TEST_DOCS_DIR / "cease_english.pdf"
CEASE_ES_PDF    = TEST_DOCS_DIR / "cease_spanish.pdf"
CEASE_FR_PDF    = TEST_DOCS_DIR / "cease_french.pdf"
IRRELEVANT_PDF  = TEST_DOCS_DIR / "invoice.pdf"
UNCERTAIN_PDF   = TEST_DOCS_DIR / "uncertain.pdf"
EMPTY_PDF       = TEST_DOCS_DIR / "empty.pdf"

make_text_pdf(CEASE_EN_PDF,
    "CEASE AND DESIST NOTICE\n"
    "To Whom It May Concern,\n"
    "I hereby demand that you immediately cease and desist all communications\n"
    "regarding account number 123456789. Direct all future correspondence\n"
    "to my attorney. Failure to comply will result in legal action.\n"
    "Signed, John Smith"
)
make_text_pdf(CEASE_ES_PDF,
    "AVISO DE CESE Y DESISTIMIENTO\n"
    "Por medio de la presente, le exijo que cese y desista de todas las\n"
    "comunicaciones relacionadas con mi cuenta numero 987654321.\n"
    "Dirijase a mi abogado para cualquier consulta futura.\n"
    "Firmado, Maria Garcia"
)
make_text_pdf(CEASE_FR_PDF,
    "AVIS DE CESSATION ET DESISTEMENT\n"
    "Je vous demande de cesser immediatement toutes communications\n"
    "concernant mon compte numero 555444333.\n"
    "Veuillez contacter mon avocat pour toute correspondance future.\n"
    "Signe, Pierre Dupont"
)
make_text_pdf(IRRELEVANT_PDF,
    "INVOICE #INV-2024-001\n"
    "Bill To: ABC Corporation\n"
    "Services Rendered: Consulting - 10 hours at $150/hr\n"
    "Total Amount Due: $1,500.00\n"
    "Payment Due: 30 days from invoice date"
)
make_text_pdf(UNCERTAIN_PDF,
    "Dear Sir/Madam,\n"
    "I am writing to express my preference to reduce the frequency\n"
    "of communications from your company if at all possible.\n"
    "Thank you for your consideration."
)
# Empty PDF (no text layer simulation via blank page)
from pypdf import PdfWriter as _PW
_w = _PW()
_w.add_blank_page(200, 200)
with open(EMPTY_PDF, "wb") as _f:
    _w.write(_f)

# =============================================================================
# HELPERS
# =============================================================================

def make_temp_dir() -> Path:
    return Path(tempfile.mkdtemp())


def mock_llm(classification: str, explanation: str, details=""):
    resp = MagicMock()
    resp.content = json.dumps({"classification": classification,
                               "explanation": explanation, "details": details})
    return patch("main.LLM", invoke=MagicMock(return_value=resp))


def run_graph(doc_name, doc_text, classification_override=None, explanation_override=None):
    graph = main.build_graph()
    state = main.DocState(
        doc_name=doc_name, doc_text=doc_text,
        classification=classification_override,
        explanation=explanation_override,
        hitl_decision=None, details=None, audit_entries=[],
    )
    return graph.invoke(state, config={"configurable": {"thread_id": f"test-{doc_name}"}})


def isolated(fn):
    """Decorator: run fn with temp DB, archive, audit; restore after."""
    def wrapper():
        tmp = make_temp_dir()
        orig = (main.DB_PATH, main.ARCHIVE, main.AUDIT_LOG)
        main.DB_PATH   = tmp / "test.db"
        main.ARCHIVE   = tmp / "archive.csv"
        main.AUDIT_LOG = tmp / "audit.log"
        main.init_db()
        try:
            fn(tmp)
        finally:
            main.DB_PATH, main.ARCHIVE, main.AUDIT_LOG = orig
            shutil.rmtree(tmp)
    wrapper.__name__ = fn.__name__
    return wrapper

# =============================================================================
# TOOL TESTS
# =============================================================================

def test_tc01_load_pdf_text_loa():
    print("\n[TC-01] load_pdf extracts text from real LoA1.pdf")
    result = main.load_pdf.invoke({"path": str(Path(__file__).parent / "data" / "pdfs" / "LoA1.pdf")})
    assert len(result) > 50 and not result.startswith("[SCANNED")
    print(f"  PASS - {len(result)} chars extracted")


def test_tc02_load_pdf_scanned_bw():
    print("\n[TC-02] load_pdf returns scanned placeholder for bw_doc_1.pdf")
    result = main.load_pdf.invoke({"path": str(Path(__file__).parent / "data" / "pdfs" / "bw_doc_1.pdf")})
    assert result.startswith("[SCANNED IMAGE PDF")
    print(f"  PASS - {result[:60]}")


def test_tc03_load_pdf_cease_english():
    print("\n[TC-03] load_pdf extracts text from synthetic English cease PDF")
    result = main.load_pdf.invoke({"path": str(CEASE_EN_PDF)})
    assert "cease" in result.lower()
    print(f"  PASS - {len(result)} chars, contains 'cease'")


def test_tc04_load_pdf_cease_spanish():
    print("\n[TC-04] load_pdf extracts text from synthetic Spanish cease PDF")
    result = main.load_pdf.invoke({"path": str(CEASE_ES_PDF)})
    assert "cese" in result.lower()
    print(f"  PASS - {len(result)} chars, contains 'cese'")


def test_tc05_load_pdf_cease_french():
    print("\n[TC-05] load_pdf extracts text from synthetic French cease PDF")
    result = main.load_pdf.invoke({"path": str(CEASE_FR_PDF)})
    assert "cesser" in result.lower() or "cessation" in result.lower()
    print(f"  PASS - {len(result)} chars")


@isolated
def test_tc06_save_to_database(tmp):
    print("\n[TC-06] save_to_database inserts row into SQLite")
    result = main.save_to_database.invoke({"doc_name": "test.pdf", "details": "stop contact"})
    conn = sqlite3.connect(main.DB_PATH)
    row = conn.execute("SELECT doc_name, details FROM cease_requests").fetchone()
    conn.close()
    assert row == ("test.pdf", "stop contact")
    print(f"  PASS - {result}")


@isolated
def test_tc07_save_to_database_multiple_rows(tmp):
    print("\n[TC-07] save_to_database stores multiple rows independently")
    main.save_to_database.invoke({"doc_name": "a.pdf", "details": "detail a"})
    main.save_to_database.invoke({"doc_name": "b.pdf", "details": "detail b"})
    conn = sqlite3.connect(main.DB_PATH)
    count = conn.execute("SELECT COUNT(*) FROM cease_requests").fetchone()[0]
    conn.close()
    assert count == 2
    print(f"  PASS - 2 rows inserted")


@isolated
def test_tc08_archive_document(tmp):
    print("\n[TC-08] archive_document writes header + row to CSV")
    main.archive_document.invoke({"doc_name": "irrel.pdf"})
    rows = list(csv.reader(open(main.ARCHIVE)))
    assert rows[0] == ["received_at", "doc_name"]
    assert rows[1][1] == "irrel.pdf"
    print(f"  PASS - CSV row written")


@isolated
def test_tc09_archive_document_no_duplicate_header(tmp):
    print("\n[TC-09] archive_document does not repeat header on second write")
    main.archive_document.invoke({"doc_name": "a.pdf"})
    main.archive_document.invoke({"doc_name": "b.pdf"})
    rows = list(csv.reader(open(main.ARCHIVE)))
    headers = [r for r in rows if r == ["received_at", "doc_name"]]
    assert len(headers) == 1
    assert len(rows) == 3  # header + 2 data rows
    print(f"  PASS - header appears once, 2 data rows")


@isolated
def test_tc10_write_audit(tmp):
    print("\n[TC-10] write_audit appends structured entry to audit.log")
    entry = main.write_audit.invoke({
        "doc_name": "doc.pdf", "classification": "Cease",
        "explanation": "Valid cease", "action": "Cease"
    })
    content = main.AUDIT_LOG.read_text(encoding="utf-8")
    assert "doc.pdf" in content and "Cease" in content
    print(f"  PASS - {entry[:80]}")


@isolated
def test_tc11_query_database_all(tmp):
    print("\n[TC-11] query_database returns all records when no filter")
    main.save_to_database.invoke({"doc_name": "x.pdf", "details": "d1"})
    main.save_to_database.invoke({"doc_name": "y.pdf", "details": "d2"})
    result = main.query_database.invoke({"doc_name": ""})
    data = json.loads(result)
    assert len(data) == 2
    print(f"  PASS - {len(data)} records returned")


@isolated
def test_tc12_query_database_filter(tmp):
    print("\n[TC-12] query_database filters by doc_name")
    main.save_to_database.invoke({"doc_name": "target.pdf", "details": "found"})
    main.save_to_database.invoke({"doc_name": "other.pdf", "details": "not found"})
    result = main.query_database.invoke({"doc_name": "target.pdf"})
    data = json.loads(result)
    assert len(data) == 1 and data[0]["doc_name"] == "target.pdf"
    print(f"  PASS - filtered to 1 record")


@isolated
def test_tc13_query_database_empty(tmp):
    print("\n[TC-13] query_database returns message when no records")
    result = main.query_database.invoke({"doc_name": ""})
    assert result == "No records found."
    print(f"  PASS - {result}")

# =============================================================================
# CLASSIFICATION AGENT TESTS
# =============================================================================

def test_tc14_classify_cease_mocked():
    print("\n[TC-14] classification_agent -> Cease (mocked LLM)")
    with mock_llm("Cease", "Explicit cease request", "Stop all contact"):
        state = main.DocState(doc_name="c.pdf", doc_text="Cease all contact.",
                              classification=None, explanation=None,
                              hitl_decision=None, details=None, audit_entries=[])
        result = main.classification_agent(state)
    assert result["classification"] == "Cease"
    assert isinstance(result["details"], str)
    print(f"  PASS - {result['classification']}")


def test_tc15_classify_irrelevant_mocked():
    print("\n[TC-15] classification_agent -> Irrelevant (mocked LLM)")
    with mock_llm("Irrelevant", "Invoice, not a cease request", ""):
        state = main.DocState(doc_name="inv.pdf", doc_text="Invoice $500 due.",
                              classification=None, explanation=None,
                              hitl_decision=None, details=None, audit_entries=[])
        result = main.classification_agent(state)
    assert result["classification"] == "Irrelevant"
    print(f"  PASS - {result['classification']}")


def test_tc16_classify_uncertain_mocked():
    print("\n[TC-16] classification_agent -> Uncertain (mocked LLM)")
    with mock_llm("Uncertain", "Ambiguous language", ""):
        state = main.DocState(doc_name="amb.pdf", doc_text="Please reduce contact.",
                              classification=None, explanation=None,
                              hitl_decision=None, details=None, audit_entries=[])
        result = main.classification_agent(state)
    assert result["classification"] == "Uncertain"
    print(f"  PASS - {result['classification']}")


def test_tc17_classify_preclassified_skips_llm():
    print("\n[TC-17] classification_agent skips LLM when already classified")
    llm_mock = MagicMock()
    llm_mock.invoke.side_effect = Exception("LLM must not be called")
    with patch("main.LLM", llm_mock):
        state = main.DocState(doc_name="s.pdf", doc_text="[SCANNED IMAGE PDF]",
                              classification="Irrelevant",
                              explanation="Scanned PDF",
                              hitl_decision=None, details=None, audit_entries=[])
        result = main.classification_agent(state)
    assert result["classification"] == "Irrelevant"
    print(f"  PASS - LLM not called")


def test_tc18_classify_malformed_json_fallback():
    print("\n[TC-18] classification_agent handles malformed JSON from LLM")
    resp = MagicMock()
    resp.content = "This is clearly a Cease and desist letter."
    llm_mock = MagicMock()
    llm_mock.invoke.return_value = resp
    with patch("main.LLM", llm_mock):
        state = main.DocState(doc_name="bad.pdf", doc_text="Cease all contact.",
                              classification=None, explanation=None,
                              hitl_decision=None, details=None, audit_entries=[])
        result = main.classification_agent(state)
    assert result["classification"] in ("Cease", "Uncertain", "Irrelevant")
    print(f"  PASS - fallback={result['classification']}")


def test_tc19_classify_details_dict_coerced_to_str():
    print("\n[TC-19] classification_agent coerces dict details to JSON string")
    resp = MagicMock()
    resp.content = json.dumps({"classification": "Cease", "explanation": "ok",
                               "details": {"account": "123", "name": "Jane"}})
    llm_mock = MagicMock()
    llm_mock.invoke.return_value = resp
    with patch("main.LLM", llm_mock):
        state = main.DocState(doc_name="d.pdf", doc_text="Cease contact.",
                              classification=None, explanation=None,
                              hitl_decision=None, details=None, audit_entries=[])
        result = main.classification_agent(state)
    assert isinstance(result["details"], str)
    print(f"  PASS - details is str: {result['details'][:50]}")

# =============================================================================
# FULL GRAPH FLOW TESTS
# =============================================================================

@isolated
def test_tc20_full_flow_cease(tmp):
    print("\n[TC-20] Full graph: Cease -> DB + Audit")
    with mock_llm("Cease", "Valid cease", "Stop contact"):
        final = run_graph("cease.pdf", "Cease all communications.")
    assert final["classification"] == "Cease"
    conn = sqlite3.connect(main.DB_PATH)
    count = conn.execute("SELECT COUNT(*) FROM cease_requests").fetchone()[0]
    conn.close()
    assert count == 1
    assert main.AUDIT_LOG.exists()
    print(f"  PASS - Cease stored in DB, audit logged")


@isolated
def test_tc21_full_flow_irrelevant(tmp):
    print("\n[TC-21] Full graph: Irrelevant -> Archive + Audit")
    with mock_llm("Irrelevant", "Not a cease request", ""):
        final = run_graph("inv.pdf", "Invoice $500.")
    assert final["classification"] == "Irrelevant"
    content = open(main.ARCHIVE).read()
    assert "inv.pdf" in content
    print(f"  PASS - archived, audit logged")


@isolated
def test_tc22_hitl_uncertain_to_cease(tmp):
    print("\n[TC-22] HITL: Uncertain -> human says 'cease' -> DB")
    with mock_llm("Uncertain", "Ambiguous", ""), patch("builtins.input", return_value="cease"):
        final = run_graph("h.pdf", "Please stop if possible.")
    assert final["classification"] == "Cease"
    assert final["hitl_decision"] == "Cease"
    conn = sqlite3.connect(main.DB_PATH)
    count = conn.execute("SELECT COUNT(*) FROM cease_requests").fetchone()[0]
    conn.close()
    assert count == 1
    print(f"  PASS - HITL->Cease, DB row inserted")


@isolated
def test_tc23_hitl_uncertain_to_irrelevant(tmp):
    print("\n[TC-23] HITL: Uncertain -> human says 'irrelevant' -> Archive")
    with mock_llm("Uncertain", "Ambiguous", ""), patch("builtins.input", return_value="irrelevant"):
        final = run_graph("h2.pdf", "Reduce contact maybe.")
    assert final["classification"] == "Irrelevant"
    assert final["hitl_decision"] == "Irrelevant"
    assert "h2.pdf" in open(main.ARCHIVE).read()
    print(f"  PASS - HITL->Irrelevant, archived")


@isolated
def test_tc24_hitl_skip(tmp):
    print("\n[TC-24] HITL: Uncertain -> human skips -> no DB, no archive")
    with mock_llm("Uncertain", "Ambiguous", ""), patch("builtins.input", return_value="skip"):
        final = run_graph("h3.pdf", "Not sure.")
    assert final["hitl_decision"] is None
    conn = sqlite3.connect(main.DB_PATH)
    count = conn.execute("SELECT COUNT(*) FROM cease_requests").fetchone()[0]
    conn.close()
    assert count == 0
    assert not main.ARCHIVE.exists()
    print(f"  PASS - skipped, nothing stored")


@isolated
def test_tc25_scanned_pdf_auto_irrelevant(tmp):
    print("\n[TC-25] Scanned PDF auto-classified Irrelevant without LLM")
    llm_mock = MagicMock()
    llm_mock.invoke.side_effect = Exception("LLM must not be called")
    with patch("main.LLM", llm_mock):
        final = run_graph("scan.pdf", "[SCANNED IMAGE PDF - no text layer detected. File: scan.pdf]",
                          classification_override="Irrelevant",
                          explanation_override="Scanned image PDF with no extractable text")
    assert final["classification"] == "Irrelevant"
    assert "scan.pdf" in open(main.ARCHIVE).read()
    print(f"  PASS - scanned PDF archived, LLM not called")

# =============================================================================
# INTEGRATION TESTS (real LLM + real PDFs)
# =============================================================================

@isolated
def test_tc26_integration_real_loa1(tmp):
    print("\n[TC-26] Integration: real LoA1.pdf -> Cease -> DB")
    text = main.load_pdf.invoke({"path": str(Path(__file__).parent / "data" / "pdfs" / "LoA1.pdf")})
    graph = main.build_graph()
    state = main.DocState(doc_name="LoA1.pdf", doc_text=text,
                          classification=None, explanation=None,
                          hitl_decision=None, details=None, audit_entries=[])
    final = graph.invoke(state, config={"configurable": {"thread_id": "tc26"}})
    assert final["classification"] == "Cease"
    conn = sqlite3.connect(main.DB_PATH)
    count = conn.execute("SELECT COUNT(*) FROM cease_requests").fetchone()[0]
    conn.close()
    assert count == 1
    print(f"  PASS - LoA1.pdf -> Cease, stored in DB")


@isolated
def test_tc27_integration_multilingual_spanish(tmp):
    print("\n[TC-27] Integration: Spanish cease PDF classified as Cease")
    text = main.load_pdf.invoke({"path": str(CEASE_ES_PDF)})
    graph = main.build_graph()
    state = main.DocState(doc_name="cease_spanish.pdf", doc_text=text,
                          classification=None, explanation=None,
                          hitl_decision=None, details=None, audit_entries=[])
    final = graph.invoke(state, config={"configurable": {"thread_id": "tc27"}})
    assert final["classification"] == "Cease"
    print(f"  PASS - Spanish cease doc -> {final['classification']}")


@isolated
def test_tc28_integration_multilingual_french(tmp):
    print("\n[TC-28] Integration: French cease PDF classified as Cease")
    text = main.load_pdf.invoke({"path": str(CEASE_FR_PDF)})
    graph = main.build_graph()
    state = main.DocState(doc_name="cease_french.pdf", doc_text=text,
                          classification=None, explanation=None,
                          hitl_decision=None, details=None, audit_entries=[])
    final = graph.invoke(state, config={"configurable": {"thread_id": "tc28"}})
    assert final["classification"] == "Cease"
    print(f"  PASS - French cease doc -> {final['classification']}")


@isolated
def test_tc29_integration_invoice_irrelevant(tmp):
    print("\n[TC-29] Integration: invoice PDF classified as Irrelevant")
    text = main.load_pdf.invoke({"path": str(IRRELEVANT_PDF)})
    graph = main.build_graph()
    state = main.DocState(doc_name="invoice.pdf", doc_text=text,
                          classification=None, explanation=None,
                          hitl_decision=None, details=None, audit_entries=[])
    final = graph.invoke(state, config={"configurable": {"thread_id": "tc29"}})
    assert final["classification"] in ("Irrelevant", "Uncertain")
    print(f"  PASS - invoice.pdf -> {final['classification']}")

# =============================================================================
# SYSTEM / UTILITY TESTS
# =============================================================================

def test_tc30_collect_pdfs_deduplication():
    print("\n[TC-30] collect_pdfs deduplicates across data/pdfs and Sample Docs")
    pdfs = main.collect_pdfs()
    names = [p.name for p in pdfs]
    assert len(names) == len(set(names)), "Duplicate PDF names found"
    print(f"  PASS - {len(pdfs)} unique PDFs, no duplicates")

# =============================================================================
# RUNNER
# =============================================================================

if __name__ == "__main__":
    tests = [
        test_tc01_load_pdf_text_loa,
        test_tc02_load_pdf_scanned_bw,
        test_tc03_load_pdf_cease_english,
        test_tc04_load_pdf_cease_spanish,
        test_tc05_load_pdf_cease_french,
        test_tc06_save_to_database,
        test_tc07_save_to_database_multiple_rows,
        test_tc08_archive_document,
        test_tc09_archive_document_no_duplicate_header,
        test_tc10_write_audit,
        test_tc11_query_database_all,
        test_tc12_query_database_filter,
        test_tc13_query_database_empty,
        test_tc14_classify_cease_mocked,
        test_tc15_classify_irrelevant_mocked,
        test_tc16_classify_uncertain_mocked,
        test_tc17_classify_preclassified_skips_llm,
        test_tc18_classify_malformed_json_fallback,
        test_tc19_classify_details_dict_coerced_to_str,
        test_tc20_full_flow_cease,
        test_tc21_full_flow_irrelevant,
        test_tc22_hitl_uncertain_to_cease,
        test_tc23_hitl_uncertain_to_irrelevant,
        test_tc24_hitl_skip,
        test_tc25_scanned_pdf_auto_irrelevant,
        test_tc26_integration_real_loa1,
        test_tc27_integration_multilingual_spanish,
        test_tc28_integration_multilingual_french,
        test_tc29_integration_invoice_irrelevant,
        test_tc30_collect_pdfs_deduplication,
    ]

    passed, failed = 0, []
    for t in tests:
        try:
            t()
            passed += 1
        except Exception as e:
            failed.append((t.__name__, str(e)))
            print(f"  FAIL - {e}")

    print(f"\n{'='*60}")
    print(f"Results: {passed}/{len(tests)} passed")
    if failed:
        print("Failed tests:")
        for name, err in failed:
            print(f"  - {name}: {err}")
    print("=" * 60)
