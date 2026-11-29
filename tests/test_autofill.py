"""'Fill the form for me': code fills a real page in a real browser and never submits. Needs Playwright."""
import http.server
import json
import threading
from pathlib import Path

import pytest

pytest.importorskip("playwright")

from agent import formfill  # noqa: E402
from agent.formfill import match_field  # noqa: E402

# Like Eightfold / Workday: inputs built by JavaScript without id or name; more fields appear after the CV upload;
# an ID field that must stay empty; a Submit button that records if anything ever pressed it.
FORM = """<!doctype html><html><body><h1>Apply: PFE Internship</h1><div id="app"></div>
<script>
window.SUBMITTED = false;
const app = document.getElementById('app');
function field(label, tag, type) {
  const w = document.createElement('div'); const l = document.createElement('span'); l.textContent = label;
  const el = document.createElement(tag); if (type) el.type = type; el.setAttribute('aria-label', label);
  w.append(l, el); app.append(w); return el;
}
setTimeout(() => {
  const cv = field('Upload your resume', 'input', 'file');
  cv.addEventListener('change', () => setTimeout(() => {
    field('First name', 'input', 'text'); field('Last name', 'input', 'text');
    const e = field('Email address', 'input', 'email'); e.value = 'parsed.from.cv@example.com';
    field('Phone number', 'input', 'tel'); field('City', 'input', 'text');
    field('LinkedIn profile', 'input', 'url'); field('National ID number', 'input', 'text');
    field('Cover letter', 'textarea'); field('Years of experience with Rust', 'input', 'text');
    const b = document.createElement('button'); b.textContent = 'Submit application';
    b.onclick = () => { window.SUBMITTED = true; fetch('/submitted'); }; app.append(b);
  }, 500));
}, 400);
</script></body></html>"""

HITS = []


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        HITS.append(self.path)
        body = FORM.encode()
        self.send_response(200)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def form_url():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/apply"
    srv.shutdown()


def packet(tmp_path: Path) -> dict:
    cv, letter = tmp_path / "CV.pdf", tmp_path / "Letter.pdf"
    cv.write_bytes(b"%PDF-1.4 cv")
    letter.write_bytes(b"%PDF-1.4 letter")
    return {"first_name": "Lina", "last_name": "Haddad", "full_name": "Lina Haddad", "email": "lina@mail.example",
            "phone": "+216 20 000 000", "location": "Tunis", "linkedin": "https://linkedin.com/in/lina", "github": "",
            "website": "", "letter_text": "Madame, Monsieur, je souhaite rejoindre votre equipe.",
            "cv_pdf": str(cv), "letter_pdf": str(letter)}


def test_fills_a_javascript_form_after_the_cv_upload_and_never_submits(form_url, tmp_path):
    HITS.clear()
    res = formfill.autofill_form(form_url, packet(tmp_path), headless=True, keep_open=False)
    assert res["ok"], res
    got = {f["field"]: f["value"] for f in res["filled"]}
    assert got["Upload your resume"] == "CV.pdf"
    assert got["First name"] == "Lina" and got["Last name"] == "Haddad" and got["Phone number"] == "+216 20 000 000"
    assert got["City"] == "Tunis" and got["LinkedIn profile"].startswith("https://linkedin.com")
    assert got["Cover letter"].startswith("Madame")
    assert got["Email address"] == "parsed.from.cv@example.com"          # what the site filled in is kept
    left = {x["field"] for x in res["left_for_user"]}
    assert "National ID number" in left and "Years of experience with Rust" in left
    assert "National ID number" not in got                                # sensitive: never filled
    assert "/submitted" not in HITS                                       # nothing pressed Submit


@pytest.mark.parametrize("label,hint,type_,tag,want", [
    ("Prénom", "", "text", "input", "first_name"), ("Nom", "", "text", "input", "last_name"),
    ("", "given-name", "text", "input", "first_name"), ("Téléphone", "", "tel", "input", "phone"),
    ("Lettre de motivation", "", "textarea", "textarea", "letter_text"), ("Résumé / CV", "", "file", "input", "cv_pdf"),
    ("Cover letter", "", "file", "input", "letter_pdf"), ("Passport number", "", "text", "input", None),
    ("Company name", "", "text", "input", None), ("Date of birth", "", "date", "input", None)])
def test_field_matching(label, hint, type_, tag, want):
    assert match_field({"label": label, "hint": hint, "type": type_, "tag": tag}) == want


def test_fill_endpoint_records_the_step_and_trusts_only_the_users_link(settings, profile, monkeypatch, tmp_path, form_url):
    import app.server as srv
    from fastapi.testclient import TestClient
    from tests.test_jobsearch import _ready_run, MockLinkedIn
    import agent.jobsearch as js
    monkeypatch.setattr(js, "_get", MockLinkedIn())
    monkeypatch.setattr(srv.S, "browser_headless", True)
    run, jid = _ready_run(settings, profile, srv, monkeypatch, tmp_path)
    c = TestClient(srv.app)
    assert c.post(f"/api/runs/{run.id}/fill", json={"job_id": jid, "form_url": "javascript:alert(1)"}).status_code == 400
    r = c.post(f"/api/runs/{run.id}/fill", json={"job_id": jid, "form_url": form_url})
    assert r.status_code == 200, r.text
    step = run.trajectory[-1]
    assert step["tool"] == "fill_application_form" and step["ok"] and step["output"]["submitted_by_agent"] is False
    assert run.ctx.jobs[jid]["apply_url"] == form_url
    assert json.dumps(step).count(list(profile.private.values())[0]) == 0
