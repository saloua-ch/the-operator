"""Form-fill mode: open an application page in a real browser, read the form, fill it.

Hard rule enforced HERE, not in the prompt: this module has no code path that clicks,
presses Enter in, or submits a form. It only sets field values and attaches the CV file.
The user reviews the filled page and clicks Submit themselves.

Runs Playwright in a child process (python -m agent.formfill <json>) so a headed browser
can stay open for the user after the agent's tool call returns.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

INSPECT_JS = r"""
() => {
  const out = [];
  const els = document.querySelectorAll('input, textarea, select');
  for (const el of els) {
    const type = (el.getAttribute('type') || el.tagName).toLowerCase();
    if (['hidden','submit','button','reset','image'].includes(type)) continue;
    let label = '';
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) label = l.innerText; }
    if (!label && el.closest('label')) label = el.closest('label').innerText;
    if (!label) label = el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.name || '';
    const sel = el.id ? `#${CSS.escape(el.id)}` : (el.name ? `[name="${el.name}"]` : null);
    if (!sel) continue;
    const opts = el.tagName === 'SELECT' ? Array.from(el.options).map(o => o.text).slice(0, 30) : undefined;
    out.push({selector: sel, label: label.trim().slice(0, 120), type, required: el.required, options: opts});
  }
  return out;
}
"""


def _launch(p, headless: bool):
    try:
        return p.chromium.launch(headless=headless, channel="chrome")
    except Exception:
        return p.chromium.launch(headless=headless)


def _worker(args: dict) -> None:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = _launch(p, headless=args.get("headless", True))
        page = browser.new_page()
        page.goto(args["url"], timeout=20000)
        page.wait_for_load_state("domcontentloaded")
        if args["op"] == "autofill":
            print(json.dumps(_autofill(page, args["packet"]), ensure_ascii=False), flush=True)
            if args.get("keep_open"):      # the user checks the page and clicks Submit; we never do
                try:
                    page.wait_for_event("close", timeout=0)
                except Exception:
                    pass
            browser.close()
            return
        if args["op"] == "inspect":
            fields = page.evaluate(INSPECT_JS)
            text = page.inner_text("body")[:8000]
            print(json.dumps({"ok": True, "fields": fields, "page_text": text}), flush=True)
            browser.close()
            return
        report = []
        for sel, val in args.get("values", {}).items():
            try:
                el = page.locator(sel).first
                tag = el.evaluate("e => e.tagName.toLowerCase()")
                typ = (el.get_attribute("type") or "").lower()
                if typ in ("submit", "button", "image", "reset"):
                    report.append({"selector": sel, "status": "refused_button"})
                    continue
                if typ == "file":
                    if args.get("cv_path"):
                        el.set_input_files(args["cv_path"])
                        report.append({"selector": sel, "status": "attached_cv"})
                    continue
                if tag == "select":
                    el.select_option(label=str(val))
                elif typ in ("checkbox", "radio"):
                    el.set_checked(bool(val))
                else:
                    el.fill(str(val))       # fill() never submits
                report.append({"selector": sel, "status": "filled"})
            except Exception as e:  # keep going, report the field
                report.append({"selector": sel, "status": f"error: {str(e)[:120]}"})
        values_now = page.evaluate("() => Object.fromEntries(Array.from(document.querySelectorAll('input,textarea,select'))"
                                   ".filter(e => e.type !== 'file' && (e.id || e.name)).map(e => [e.id ? '#' + e.id : e.name, e.value]))")
        print(json.dumps({"ok": True, "report": report, "values_now": values_now, "url": page.url}), flush=True)
        if args.get("keep_open"):
            # Leave the window for the user: they check it and click Submit themselves.
            try:
                page.wait_for_event("close", timeout=0)
            except Exception:
                pass
        browser.close()


# ------------------------------------------------------------------ autofill: no model, the user asked for it
# Every input gets a stable handle (data-op-i) so it can be filled in the same page, even on JavaScript sites
# whose inputs have no id or name (Eightfold, Workday, …).
AUTOFILL_JS = r"""
() => {
  const out = [];
  document.querySelectorAll('input, textarea, select').forEach((el, i) => {
    const type = (el.getAttribute('type') || el.tagName).toLowerCase();
    if (['hidden','submit','button','reset','image','password','search'].includes(type)) return;
    el.setAttribute('data-op-i', String(i));
    let label = '';
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) label = l.innerText; }
    if (!label && el.closest('label')) label = el.closest('label').innerText;
    if (!label && el.getAttribute('aria-labelledby')) {
      const l = document.getElementById(el.getAttribute('aria-labelledby').split(' ')[0]); if (l) label = l.innerText; }
    const r = el.getBoundingClientRect(), shown = r.width > 0 && r.height > 0;
    // No label (common for upload zones): the first short text around the field, e.g. "Additional Attachments".
    let near = '';
    if (!label) { let a = el.parentElement;
      for (let k = 0; a && k < 6; k++, a = a.parentElement) { const t = (a.innerText || '').trim(); if (t.length > 300) break; if (t.length > 2) near = t; } }
    out.push({i: String(i), tag: el.tagName.toLowerCase(), type, label: (label || '').trim().slice(0, 120),
              near: near.replace(/\s+/g, ' ').slice(0, 300),
              aria: (el.getAttribute('aria-label') || el.getAttribute('placeholder') || '').trim().slice(0, 80),
              hint: [el.getAttribute('aria-label'), el.getAttribute('placeholder'), el.name, el.id,
                     el.getAttribute('autocomplete'), el.getAttribute('accept')].filter(Boolean).join(' ').slice(0, 200),
              value: type === 'file' ? '' : (el.value || ''), shown});
  });
  return out;
}
"""

_RULES = [  # (what, regex on label + attributes). First match wins; order matters ("first name" before "name").
    ("email", r"e-?mail|courriel"),
    ("first_name", r"first.?name|given.?name|pr[ée]nom|vorname|\bfname\b"),
    ("last_name", r"last.?name|family.?name|surname|\bnom de famille\b|nachname|\blname\b|^\s*nom\s*\*?\s*$"),
    ("full_name", r"full.?name|nom complet|your name|\bname\b"),
    ("phone", r"phone|t[ée]l[ée]phone|mobile|\btel\b|cell"),
    ("linkedin", r"linkedin"),
    ("github", r"github"),
    ("website", r"website|portfolio|site web|personal.?(site|page)|\burl\b"),
    ("location", r"\bcity\b|ville|location|localisation|address-level2|current.?location|\bwohnort\b"),
    ("letter_text", r"cover.?letter|lettre|motivation|anschreiben|why.*(join|interested|apply)|message"),
]


def match_field(f: dict) -> str | None:
    """Which piece of the applicant packet a form field asks for, or None. Sensitive fields are never matched."""
    import re as _re
    from agent.guards import is_sensitive_field
    text = f"{f.get('label', '')} {f.get('hint', '')}".lower()
    if is_sensitive_field(text):
        return None
    if f["type"] == "file":
        around = f"{text} {f.get('near', '')}".lower()
        return ("letter_pdf" if _re.search(r"cover|lettre|motivation|anschreiben|additional|attachment|other doc|"
                                           r"pi[èe]ces? jointes|autres? documents", around) else "cv_pdf")
    if f["tag"] == "select" or f["type"] in ("checkbox", "radio", "date", "number"):
        return None
    for what, rx in _RULES:
        if _re.search(rx, text):
            if what == "letter_text" and f["tag"] != "textarea":
                continue
            if what == "full_name" and _re.search(r"company|school|universit|employer|entreprise|soci[ée]t[ée]|"
                                                    r"manager|reference|r[ée]f[ée]rent|contact", text):
                continue
            return what
    return None


def _autofill(page, packet: dict) -> dict:
    from agent.guards import is_sensitive_field
    filled, left, used_files = [], [], set()

    def settle(ms=15000):
        try:
            page.wait_for_load_state("networkidle", timeout=ms)
        except Exception:
            pass

    def one_pass(files_only: bool):
        fields = page.evaluate(AUTOFILL_JS)
        has_country_code = any(re.search(r"country.?code|indicatif|dial", f"{f['label']} {f['hint']}", re.I) for f in fields)
        for f in fields:
            what = match_field(f)
            name = f["label"] or f.get("aria") or f.get("near", "")[:60] or f["hint"][:60] or f["type"]
            if f["type"] == "file":
                if not files_only or what in used_files or not packet.get(what):
                    continue
                try:
                    page.locator(f'[data-op-i="{f["i"]}"]').set_input_files(packet[what])
                    used_files.add(what)
                    filled.append({"field": "CV (upload)" if what == "cv_pdf" else "Cover letter (upload)",
                                   "value": Path(packet[what]).name})
                except Exception as e:
                    left.append({"field": name, "why": f"upload failed: {str(e)[:80]}"})
                continue
            if files_only or not f["shown"]:
                continue
            if not what or not packet.get(what):
                if (f["label"] or f["hint"]) and not f["value"]:
                    why = ("private: fill it in yourself" if is_sensitive_field(f"{f['label']} {f['hint']}")
                           else "not in your profile" if what is None else "empty in your profile")
                    left.append({"field": name, "why": why})
                continue
            if f["value"].strip():
                filled.append({"field": name, "value": f["value"], "note": "already filled by the site"})
                continue
            val = str(packet[what])
            if what == "phone" and has_country_code:
                # The form asks for the country code separately (a dropdown the user picks): digits only here.
                val = re.sub(r"\D", "", re.sub(r"^\s*(\+|00)\d{1,3}[\s.-]+", "", val))
            if what == "location" and re.search(r"city|ville|stadt", f"{f['label']} {f['hint']}", re.I):
                val = val.split(",")[0].strip()                     # "Tunis, Tunisia" -> "Tunis" for a City field
            try:
                page.locator(f'[data-op-i="{f["i"]}"]').fill(val)     # fill() never submits
                filled.append({"field": name, "value": val[:80] + ("…" if len(val) > 80 else "")})
            except Exception as e:
                left.append({"field": name, "why": f"could not type here: {str(e)[:80]}"})

    settle()
    try:
        page.wait_for_selector("input, textarea", timeout=15000)
    except Exception:
        pass
    one_pass(files_only=True)        # many sites read the CV and then show (or pre-fill) the other fields
    if used_files:
        page.wait_for_timeout(3000)
        settle(10000)
    one_pass(files_only=False)
    try:                              # put the filled window in front of the user's browser, at the top of the form
        page.bring_to_front()
        page.evaluate("() => window.scrollTo(0, 0)")
    except Exception:
        pass
    seen, uniq = set(), []
    for x in left:
        if x["field"] not in seen and not any(f["field"] == x["field"] for f in filled):
            seen.add(x["field"])
            uniq.append(x)
    return {"ok": True, "filled": filled, "left_for_user": uniq[:25], "url": page.url, "title": page.title()}


def _run(args: dict, timeout: float = 60) -> dict:
    cmd = [sys.executable, "-m", "agent.formfill", json.dumps(args)]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    if args.get("keep_open"):
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                encoding="utf-8", errors="replace", env=env)
        line = proc.stdout.readline()          # first line = result; process keeps the window open
        if not line:
            return {"ok": False, "error": (proc.stderr.read() or "browser failed")[-400:]}
        return json.loads(line)
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=timeout,
                       encoding="utf-8", errors="replace", env=env)
    if r.returncode != 0 or not r.stdout.strip():
        return {"ok": False, "error": (r.stderr or "browser failed")[-400:]}
    return json.loads(r.stdout.strip().splitlines()[-1])


def inspect_form(url: str) -> dict:
    return _run({"op": "inspect", "url": url, "headless": True})


def fill_form(url: str, values: dict[str, str], cv_path: str | None, headless: bool, keep_open: bool) -> dict:
    return _run({"op": "fill", "url": url, "values": values, "cv_path": cv_path, "headless": headless, "keep_open": keep_open})


def autofill_form(url: str, packet: dict, headless: bool, keep_open: bool) -> dict:
    """Open the form, attach the CV (and letter), fill the fields it recognises from the packet. Never submits."""
    return _run({"op": "autofill", "url": url, "packet": packet, "headless": headless, "keep_open": keep_open}, timeout=90)


if __name__ == "__main__":
    _worker(json.loads(sys.argv[1]))