"""
LEAD FINDER (runs on GitHub)
 
Reads your Settings from your Google Sheet (through your secret link)
Asks Groq to search the web for new leads
Asks Groq to draft a short outreach email for each lead
Sends the leads and drafts back to your Sheet
 
Secrets it needs (set in GitHub: Settings > Secrets and variables > Actions):
  SHEET_URL     your Apps Script Web app URL (ends in /exec)
  SHEET_SECRET  the secret you saved in Script Properties
  GROQ_API_KEY  your Groq key (starts with gsk_)
"""
 
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
 
import requests
 
SHEET_URL = os.environ.get("SHEET_URL", "").strip()
SHEET_SECRET = os.environ.get("SHEET_SECRET", "").strip()
GROQ_KEY = os.environ.get("GROQ_API_KEY", "").strip()
MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
PKT = timezone(timedelta(hours=5))
 
 
def stop(message):
    """Print a clear error and end the run."""
    print("ERROR: " + message)
    sys.exit(1)
 
 
# ---------------------------------------------------------------
# 1. Talk to your Google Sheet
# ---------------------------------------------------------------
 
def get_settings():
    """Reads your Settings and the companies you already have."""
    r = requests.get(SHEET_URL, params={"secret": SHEET_SECRET}, timeout=60)
    if r.status_code != 200:
        stop(f"Sheet link returned {r.status_code}. Check SHEET_URL.")
    try:
        data = r.json()
    except ValueError:
        stop("Sheet link did not return data. Check that SHEET_URL ends in /exec "
             "and that Who has access is set to Anyone.")
    if not data.get("ok"):
        stop("Sheet refused the request: " + str(data.get("error")) + ". Check SHEET_SECRET.")
    return data.get("settings", {}), data.get("companies", [])
 
 
def send_to_sheet(leads):
    """Adds the leads to your Leads tab."""
    r = requests.post(SHEET_URL, json={"secret": SHEET_SECRET, "leads": leads}, timeout=60)
    try:
        data = r.json()
    except ValueError:
        stop(f"Sheet did not accept the leads (status {r.status_code}).")
    if not data.get("ok"):
        stop("Sheet refused the leads: " + str(data.get("error")))
    return data.get("added", 0)
 
 
# ---------------------------------------------------------------
# 2. Talk to Groq
# ---------------------------------------------------------------
 
def ask_groq(system, user, search=False):
    """Sends one request to Groq and returns the text of the answer."""
    body = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": 0.3,
        "max_completion_tokens": 4096,
    }
    if search:
        body["tools"] = [{"type": "browser_search"}]
        body["tool_choice"] = "required"
        body["reasoning_effort"] = "medium"
 
    headers = {"Authorization": "Bearer " + GROQ_KEY}
    for attempt in range(3):
        r = requests.post(GROQ_URL, json=body, headers=headers, timeout=180)
        if r.status_code == 429:
            print("Groq is busy, waiting 20 seconds...")
            time.sleep(20)
            continue
        if r.status_code != 200:
            stop(f"Groq error {r.status_code}: {r.text[:300]}")
        return r.json()["choices"][0]["message"].get("content") or ""
    stop("Groq is still busy after 3 tries. Run the workflow again in a minute.")
 
 
def pull_json(text, opener):
    """Finds the JSON list [..] or object {..} inside the AI reply."""
    closer = "]" if opener == "[" else "}"
    start, end = text.find(opener), text.rfind(closer)
    if start == -1 or end <= start:
        return None
    try:
        return json.loads(text[start:end + 1])
    except ValueError:
        return None
 
 
# ---------------------------------------------------------------
# 3. Find leads
# ---------------------------------------------------------------
 
def find_leads(settings, companies):
    context = str(settings.get("Lead context", "")).strip()
    if not context:
        stop('Fill in "Lead context" in your Settings tab.')
    location = str(settings.get("Location", "") or "anywhere").strip()
    try:
        count = min(int(settings.get("How many leads") or 3), 5)
    except ValueError:
        count = 3
 
    system = (
        "You are a careful B2B lead researcher. Use browser search to find REAL people or businesses. "
        "Only use contact details that are publicly listed on an official company website, "
        "a business directory or a professional profile. Never guess or make up an email, "
        "phone number or link. If you cannot find a detail, leave it as an empty string. "
        "Reply with ONLY a JSON array, no other text."
    )
    skip = ""
    if companies:
        skip = "Do NOT include these companies, I already have them: " + ", ".join(companies) + "\n"
    user = (
        f"Find {count} leads that match this description:\n{context}\n\n"
        f"Location: {location}\n{skip}\n"
        "Return a JSON array. Each item must have exactly these keys:\n"
        '{"name": "", "role": "", "company": "", "email": "", "phone": "", "linkedin": "", '
        '"website": "", "location": "", "details": "2 lines about them", '
        '"why_fit": "1 line on why they match my description", '
        '"source": "URL where you found the contact details"}'
    )
 
    print(f"Searching the web for {count} leads...")
    leads = pull_json(ask_groq(system, user, search=True), "[")
    if not isinstance(leads, list):
        stop("Could not read leads from the AI reply. Run the workflow again.")
 
    # Keep only real entries, and drop companies you already have
    have = {c.strip().lower() for c in companies}
    fresh = []
    for lead in leads:
        if not isinstance(lead, dict) or not (lead.get("name") or lead.get("company")):
            continue
        company = str(lead.get("company", "")).strip().lower()
        if company and company in have:
            continue
        have.add(company)
        fresh.append(lead)
    return fresh
 
 
# ---------------------------------------------------------------
# 4. Draft an email for each lead
# ---------------------------------------------------------------
 
def draft_email(lead, settings):
    system = (
        "You write short, warm, specific outreach emails. Rules: under 120 words, "
        "mention one real detail about the lead, make one clear and easy ask, "
        "never invent facts about the sender or the lead, no hype words. "
        'Reply with ONLY a JSON object: {"subject": "", "body": ""}'
    )
    user = (
        "About me: " + str(settings.get("About me", "")) + "\n"
        "What I am looking for: " + str(settings.get("Lead context", "")) + "\n"
        "Sign off with: " + str(settings.get("Signature", "")) + "\n\n"
        "Write an email to this lead:\n" + json.dumps(lead, ensure_ascii=False)
    )
    email = pull_json(ask_groq(system, user), "{")
    if not isinstance(email, dict):
        return "", ""
    return str(email.get("subject", "")), str(email.get("body", ""))
 
 
# ---------------------------------------------------------------
# Run everything
# ---------------------------------------------------------------
 
def main():
    if not (SHEET_URL and SHEET_SECRET and GROQ_KEY):
        stop("Missing a secret. Add SHEET_URL, SHEET_SECRET and GROQ_API_KEY in GitHub.")
 
    settings, companies = get_settings()
    print(f"Read your Settings. You already have {len(companies)} companies.")
 
    leads = find_leads(settings, companies)
    if not leads:
        print("No new leads this time. Try a broader Lead context.")
        return
    print(f"Found {len(leads)} new lead(s). Drafting emails...")
 
    now = datetime.now(PKT).strftime("%Y-%m-%d %H:%M")
    for lead in leads:
        subject, body = draft_email(lead, settings)
        lead["subject"], lead["draft"] = subject, body
        lead["found_at"] = now
        lead["status"] = "Draft ready" if body else "New"
        print(" - " + str(lead.get("name") or "") + " at " + str(lead.get("company") or ""))
 
    added = send_to_sheet(leads)
    print(f"Done: {added} lead(s) added to your Sheet.")
 
 
if __name__ == "__main__":
    main()
