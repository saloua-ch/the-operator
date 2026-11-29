"""Job search and job reading in plain code: no model, no browser, no tokens.

LinkedIn serves a public, no-login version of its job list and job pages ("guest" pages, the ones
search engines index). We read those with httpx + BeautifulSoup:

  search:  https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=..&location=..&start=0
  posting: https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/<job id>

Everything read here is UNTRUSTED (it is written by whoever posted the job). Titles and companies are
shown to the user to choose from; the posting text reaches the model only wrapped as untrusted data.
"""
from __future__ import annotations

import html as htmllib
import re
import time
from urllib.parse import quote_plus, unquote, urlparse

import httpx

from .profile import BROWSER_UA

LI_SEARCH = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords={q}&location={loc}&start={start}"
LI_POSTING = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{id}"
LI_VIEW = "https://www.linkedin.com/jobs/view/{id}"
LI_ID_RX = re.compile(r"/jobs/view/(?:[^/?#]*-)?(\d{6,})")
LI_ID_PARAM_RX = re.compile(r"[?&]currentJobId=(\d{6,})")
HEADERS = {"User-Agent": BROWSER_UA, "Accept-Language": "fr,en;q=0.8"}
PAGE_SIZE = 10   # LinkedIn returns up to 10 cards per page


class SearchError(Exception):
    """Search failed in a way the user should hear about (blocked, rate limited, offline)."""


def _clean(s) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(str(s or ""))).strip()


RETRY_WAITS = (1.5, 4.0)   # LinkedIn answers 429 at random even to single requests: wait and ask again


def _get(url: str, client: httpx.Client | None, timeout: float) -> httpx.Response:
    for wait in (*RETRY_WAITS, None):
        try:
            if client is not None:
                r = client.get(url, headers=HEADERS, timeout=timeout, follow_redirects=True)
            else:
                r = httpx.get(url, headers=HEADERS, timeout=timeout, follow_redirects=True)
        except httpx.HTTPError as e:
            raise SearchError(f"Could not reach LinkedIn ({type(e).__name__}). Check your internet connection.") from e
        if r.status_code != 429 or wait is None:
            return r
        time.sleep(wait)
    return r


# ------------------------------------------------------------------ ids and links
def linkedin_job_id(url: str) -> str | None:
    """The numeric LinkedIn job id in a job link, or None if this is not a LinkedIn job link."""
    if "linkedin.com" not in (urlparse(url).netloc or ""):
        return None
    m = LI_ID_RX.search(urlparse(url).path) or LI_ID_PARAM_RX.search(url)
    return m.group(1) if m else None


def canonical_linkedin_url(job_id: str) -> str:
    return LI_VIEW.format(id=job_id)


# ------------------------------------------------------------------ search
def parse_search_cards(html: str) -> list[dict]:
    """Job cards from a LinkedIn guest search page -> [{title, company, location, url, posted, linkedin_id}]."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for card in soup.select("div.base-card, div.job-search-card, li > div[data-entity-urn]"):
        urn = card.get("data-entity-urn", "")
        link = card.select_one("a.base-card__full-link") or card.select_one("a[href*='/jobs/view/']")
        url = (link.get("href") if link else "") or ""
        jid = (re.search(r"jobPosting:(\d+)", urn) or [None, None])[1] or linkedin_job_id(url)
        if not jid:
            continue
        title = card.select_one(".base-search-card__title") or card.select_one("h3")
        company = card.select_one(".base-search-card__subtitle") or card.select_one("h4")
        location = card.select_one(".job-search-card__location")
        posted = card.select_one("time")
        out.append({"title": _clean(title.get_text() if title else ""),
                    "company": _clean(company.get_text() if company else ""),
                    "location": _clean(location.get_text() if location else ""),
                    "url": canonical_linkedin_url(jid), "linkedin_id": jid,
                    "posted": _clean(posted.get("datetime") or posted.get_text()) if posted else "",
                    "source": "linkedin"})
    return out


POSTED = {"day": "r86400", "week": "r604800", "month": "r2592000"}   # LinkedIn's "Date posted" filter


def search_linkedin(query: str, location: str = "", limit: int = 10, client: httpx.Client | None = None,
                    timeout: float = 15, start: int = 0, posted: str = "") -> list[dict]:
    """Search LinkedIn's public job list (LinkedIn's own order: most relevant first). `start` skips that many
    results (for "More results"), `posted` = day | week | month keeps only recent offers."""
    query, location = query.strip(), location.strip()
    if len(query) < 2:
        raise SearchError("Type at least two letters to search.")
    limit = max(1, min(limit, 30))
    start = max(0, min(int(start), 975))
    extra = f"&f_TPR={POSTED[posted]}" if posted in POSTED else ""
    seen: set[str] = set()
    jobs: list[dict] = []
    first = start
    for start in range(first, first + limit + PAGE_SIZE, PAGE_SIZE):
        r = _get(LI_SEARCH.format(q=quote_plus(query), loc=quote_plus(location), start=start) + extra, client, timeout)
        if r.status_code == 429:
            if jobs:
                break
            raise SearchError("LinkedIn is limiting requests right now (too many searches). Wait a minute and try again.")
        if r.status_code in (400, 404) and (start > first or first > 0):
            break                                   # no more pages
        if r.status_code >= 400:
            raise SearchError(f"LinkedIn answered with error {r.status_code}. Try again later, or paste a job link instead.")
        page = parse_search_cards(r.text)
        if not page:
            break
        for j in page:
            if j["linkedin_id"] not in seen:
                seen.add(j["linkedin_id"])
                jobs.append(j)
        if len(jobs) >= limit or len(page) < PAGE_SIZE:
            break
    return jobs[:limit]


# ------------------------------------------------------------------ one posting
def parse_posting(html: str, job_id: str) -> dict:
    """A LinkedIn guest job page -> {title, company, location, text, apply_url}."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")

    def txt(*selectors) -> str:
        for sel in selectors:
            el = soup.select_one(sel)
            if el and _clean(el.get_text()):
                return _clean(el.get_text())
        return ""

    title = txt("h2.top-card-layout__title", "h1.top-card-layout__title", "h2", "h1")
    company = txt("a.topcard__org-name-link", "span.topcard__flavor a", "span.topcard__flavor")
    location = txt("span.topcard__flavor--bullet", ".topcard__flavor-row .topcard__flavor--bullet")
    body = soup.select_one("div.show-more-less-html__markup") or soup.select_one("div.description__text") \
        or soup.select_one("section.description")
    text = body.get_text("\n") if body else ""
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    criteria = []
    for item in soup.select("li.description__job-criteria-item"):
        k = txt_of(item.select_one("h3"))
        v = txt_of(item.select_one("span"))
        if k and v:
            criteria.append(f"{k}: {v}")
    if criteria:
        text += "\n\n" + "\n".join(criteria)
    # Jobs that are applied for on the company's own site carry that link in a hidden, commented-out <code> tag.
    apply_url = ""
    code = soup.find("code", id="applyUrl")
    if code is not None:
        m = re.search(r'"(https?://[^"]+)"', str(code))
        if m:
            apply_url = htmllib.unescape(m.group(1))
            q = re.search(r"[?&]url=([^&]+)", apply_url)        # LinkedIn sometimes wraps it in a redirect
            if q and "linkedin.com" in apply_url:
                apply_url = unquote(q.group(1))
    return {"title": title, "company": company, "location": location, "text": text[:20000],
            "apply_url": apply_url, "url": canonical_linkedin_url(job_id), "linkedin_id": job_id}


def txt_of(el) -> str:
    return _clean(el.get_text()) if el is not None else ""


def read_linkedin_job(url_or_id: str, client: httpx.Client | None = None, timeout: float = 15) -> dict:
    """Read one LinkedIn posting by link or id, without logging in."""
    job_id = url_or_id if url_or_id.isdigit() else linkedin_job_id(url_or_id)
    if not job_id:
        raise SearchError("This is not a LinkedIn job link (expected something like linkedin.com/jobs/view/1234567890).")
    r = _get(LI_POSTING.format(id=job_id), client, timeout)
    if r.status_code == 429:
        raise SearchError("LinkedIn is limiting requests right now. Wait a minute and try again.")
    if r.status_code == 404:
        raise SearchError("LinkedIn says this job does not exist any more (it may have been closed).")
    if r.status_code >= 400:
        raise SearchError(f"LinkedIn answered with error {r.status_code} for this job.")
    page = parse_posting(r.text, job_id)
    if len(page["text"]) < 100:
        raise SearchError("LinkedIn returned the job page without its description (it may need a login).")
    return page
