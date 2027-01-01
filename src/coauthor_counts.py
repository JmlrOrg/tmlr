"""
TMLR author-count reporter, coded up using Opus 5.6.

Log in with your OpenReview account; this lists each paper YOU submitted to TMLR
(Transactions on Machine Learning Research) during the last 365 days, and ends
with a comma-separated list of the number of authors on each paper.

Your identity is taken from the authenticated session, so you are not normally
asked for a profile id.

Setup:
    pip install openreview-py          # requires Python 3.9+
Run:
    python coauthor_counts.py

Notes:
  * TMLR is hosted on OpenReview's API v2 (https://api2.openreview.net).
  * Papers are matched by authorship: a paper counts if you are listed among its
    authors, whether or not you were the one who submitted it. The query is
    permission-aware, so your own under-review double-blind papers are included.
  * Accepted, rejected, withdrawn and desk-rejected papers all count, by design.
  * "Last 365 days" is a sliding window ending at the moment you run the script,
    based on each paper's submission timestamp (note.cdate). Dates print in UTC.
"""

import sys
import json
import base64
import getpass
from datetime import datetime, timedelta, timezone

import requests            # installed with openreview-py
import openreview          # pip install openreview-py
import openreview.api      # API v2 client lives here


# Every paper submitted to TMLR carries this invitation on its submission note.
TMLR_SUBMISSION_INVITATION = "TMLR/-/Submission"

# Count papers submitted within this many days before now.
WINDOW_DAYS = 365

API_ERRORS = (openreview.OpenReviewException, requests.RequestException)


def warn(message):
    print(f"WARNING: {message}", file=sys.stderr)


# --- Reading notes -------------------------------------------------------------

def note_invitations(note):
    """Return a note's invitation id(s) as a list (v2 uses .invitations)."""
    invs = getattr(note, "invitations", None)
    if invs:
        return invs
    inv = getattr(note, "invitation", None)   # v1 fallback
    return [inv] if inv else []


def field_value(note, name):
    """Value of a content field, or None if it is missing or hidden."""
    field = (note.content or {}).get(name)
    return field.get("value") if isinstance(field, dict) else field


def count_authors(note):
    """Number of authors on a note, or 0 if no author list is readable."""
    for name in ("authorids", "authors"):
        value = field_value(note, name)
        if isinstance(value, list) and value:
            return len(value)
    return 0


# --- Identity ------------------------------------------------------------------

def author_identifiers(profile):
    """All tilde-ids tied to one profile (a person may have several names)."""
    ids = {profile.id} if getattr(profile, "id", None) else set()
    content = getattr(profile, "content", None) or {}
    for name in content.get("names", []) or []:
        if name and name.get("username"):
            ids.add(name["username"])
    return ids


def _tilde_from_token(token):
    """Pull a ~Tilde_Id out of a JWT auth token's payload."""
    if not token:
        return None
    try:
        payload_b64 = token.split(".")[1]
        payload_b64 += "=" * (-len(payload_b64) % 4)          # pad base64
        payload = json.loads(base64.urlsafe_b64decode(payload_b64.encode()))
    except Exception:
        return None
    stack = [payload]                                          # walk the JSON
    while stack:
        cur = stack.pop()
        if isinstance(cur, str) and cur.startswith("~") and cur[-1:].isdigit():
            return cur
        if isinstance(cur, dict):
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return None


def session_user_id(client):
    """The logged-in user's ~Tilde_Id, read from the session (no prompt).

    The client caches a profile/user at login; if not, recover the id from the
    auth token. Only values that look like a tilde id are accepted.
    """
    cached = getattr(client, "profile", None)
    cid = getattr(cached, "id", None)
    if isinstance(cid, str) and cid.startswith("~"):
        return cid

    user = getattr(client, "user", None)
    if isinstance(user, dict):
        uid = user.get("id") or (user.get("profile") or {}).get("id")
        if isinstance(uid, str) and uid.startswith("~"):
            return uid

    return _tilde_from_token(getattr(client, "token", None))


def fetch_profile(client, tilde_id):
    """Full Profile for a tilde id, or None if it can't be retrieved."""
    try:
        profiles = client.search_profiles(ids=[tilde_id])
    except API_ERRORS as err:
        warn(f"profile lookup failed: {err}")
        return None
    return profiles[0] if profiles else None


# --- Main ----------------------------------------------------------------------

def main():
    incomplete = False     # set when something may have been missed

    # --- 1. Log in -------------------------------------------------------------
    login_email = input("OpenReview login email: ").strip()
    password = getpass.getpass("OpenReview password: ")
    if not login_email or not password:
        sys.exit("Email and password are both required.")

    try:
        client = openreview.api.OpenReviewClient(
            baseurl="https://api2.openreview.net",
            username=login_email,
            password=password,
        )
    except API_ERRORS as err:
        sys.exit(f"Login failed: {err}")

    # --- 2. Figure out who you are ---------------------------------------------
    uid = session_user_id(client)
    typed_id = not uid
    if typed_id:
        uid = input("Couldn't read your identity from the session. "
                    "Enter your ~Tilde_Id: ").strip()
        if not uid.startswith("~"):
            sys.exit("A profile id must start with '~', e.g. ~Jane_Doe1.")

    profile = fetch_profile(client, uid)
    if profile is not None:
        tilde_ids = {uid} | author_identifiers(profile)
    elif typed_id:
        sys.exit(f"Could not find an OpenReview profile for {uid}.")
    else:
        tilde_ids = {uid}
        incomplete = True
        warn(f"searching only for {uid}; papers listed under your other "
             "name ids may be missing.")

    # OpenReview masks emails in profiles, so other addresses must be typed in.
    extra = input("Other emails coauthors may have listed for you "
                  "(comma-separated, Enter to skip): ")
    emails = {e.strip().lower() for e in [login_email, *extra.split(",")]
              if "@" in e}

    print(f"\nAnalyzing TMLR submissions for {uid}")

    # --- 3. Collect your TMLR submissions --------------------------------------
    # content={'authorids': ...} returns your papers across all venues
    # (permission-aware); keep the TMLR submissions. get_all_notes() paginates.
    tmlr_notes = {}
    for identifier in [*sorted(tilde_ids), *sorted(emails)]:
        try:
            notes = client.get_all_notes(content={"authorids": identifier})
        except API_ERRORS as err:
            if not identifier.startswith("~"):
                warn(f"search for {identifier} failed: {err}")
                incomplete = True
                continue
            sys.exit(f"Search for {identifier} failed: {err}")
        for note in notes:
            if TMLR_SUBMISSION_INVITATION in note_invitations(note):
                tmlr_notes[note.id] = note

    # --- 4. Filter to the sliding window and count authors ---------------------
    window_start = datetime.now(timezone.utc) - timedelta(days=WINDOW_DAYS)
    counts = []
    num_papers = 0
    for note in sorted(tmlr_notes.values(), key=lambda n: n.cdate or n.tcdate or 0):
        title = field_value(note, "title") or "(title hidden)"

        submitted_ms = note.cdate if note.cdate is not None else note.tcdate
        if submitted_ms is None:
            warn(f"no submission date for {note.id} ({title}); not counted.")
            incomplete = True
            continue
        submitted = datetime.fromtimestamp(submitted_ms / 1000, tz=timezone.utc)
        if submitted <= window_start:
            continue
        num_papers += 1

        num_authors = count_authors(note)
        if num_authors == 0:
            warn(f"no readable author list for {note.id} ({title}); "
                 "left out of the author counts.")
            incomplete = True
            print(f"[{submitted.date()}]  ? authors  {title}")
            continue

        counts.append(num_authors)
        print(f"[{submitted.date()}] {num_authors:>2} authors  {title}")

    print(f"\n{num_papers} TMLR submission(s) in the last {WINDOW_DAYS} days "
          f"(since {window_start:%Y-%m-%d %H:%M} UTC)")
    if incomplete:
        print("NOTE: these results may be incomplete; see the warnings above.")

    # --- 5. Final labeled output, last line ------------------------------------
    print(f"\nNumber of authors: {','.join(str(c) for c in counts)}")


if __name__ == "__main__":
    main()
