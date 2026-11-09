"""Google sign-in, restricted to verified IITGN Workspace accounts (SPEC T1).

The network call that fetches a token's claims from Google is kept apart from
the rules that decide who is allowed, so the rules are pure and tested:

- `google_claims_ok` - the token was issued by Google, for one of *our*
  client IDs (`aud`), and the email is verified. Our client IDs are the web
  page's (`GOOGLE_CLIENT_ID`) and the InsIIT mobile app's
  (`INSIIT_GOOGLE_CLIENT_ID`), whose Cabshare screen signs in with the same
  Google account and sends us its Google ID token;
- `identity_allowed` - the account belongs to the IITGN Google Workspace:
  `hd` is exactly `iitgn.ac.in` and so is the email's domain. A personal
  Google account registered with an IITGN address has no `hd` and is refused.

There is no other way in: no development or email-only sign-in (issue #14).
InsIIT's Firebase ID tokens are not accepted either: they carry no `hd`, so
they cannot tell a Workspace account from a personal one.
"""
import json
import os
import urllib.parse
import urllib.request

DOMAIN = "iitgn.ac.in"
SUFFIX = "@" + DOMAIN
ISSUERS = ("accounts.google.com", "https://accounts.google.com")


class AuthError(Exception):
    pass


def allowed_client_ids():
    """Every OAuth client ID whose Google ID tokens we accept: the web page's
    (`GOOGLE_CLIENT_ID`, one ID - it is also handed to the page by /config)
    first, then the InsIIT app's (`INSIIT_GOOGLE_CLIENT_ID`, which may list
    several, comma-separated, e.g. a dev and a release build)."""
    ids = [os.environ.get("GOOGLE_CLIENT_ID", "").strip()]
    ids += os.environ.get("INSIIT_GOOGLE_CLIENT_ID", "").split(",")
    out = []
    for cid in (c.strip() for c in ids):
        if cid and cid not in out:
            out.append(cid)
    return tuple(out)


def _as_ids(client_id):
    if isinstance(client_id, str):
        return (client_id,) if client_id else ()
    return tuple(c for c in (client_id or ()) if c)


def identity_allowed(claims):
    """True only for a verified email of the IITGN Google Workspace.

    Rejects other domains, unverified emails, missing fields, a missing or
    different `hd` (hosted domain), and lookalikes such as
    `iitgn.ac.in.evil.com` or `xiitgn.ac.in` - the domain is compared exactly.
    """
    if not isinstance(claims, dict):
        return False
    if claims.get("email_verified") is not True:
        return False
    hd = claims.get("hd")
    if not isinstance(hd, str) or hd.lower() != DOMAIN:
        return False
    email = claims.get("email")
    if not isinstance(email, str) or email.count("@") != 1:
        return False
    local, _, domain = email.partition("@")
    if not local:
        return False
    return domain.lower() == DOMAIN


def google_claims_ok(claims, client_id):
    """Check what Google said about a token before trusting any of it.

    `client_id` is one client ID or several. Returns the claims with
    `email_verified` as a real bool (Google sends a string). Raises AuthError
    if the token was not issued by Google or was issued for a different app
    (`aud` is none of our client IDs)."""
    client_ids = _as_ids(client_id)
    if not client_ids:
        raise AuthError("GOOGLE_CLIENT_ID is not configured")
    if not isinstance(claims, dict):
        raise AuthError("Google could not verify this sign-in")
    if claims.get("iss") not in ISSUERS:
        raise AuthError("token was not issued by Google")
    if claims.get("aud") not in client_ids:
        raise AuthError("token was not issued for this app")
    claims = dict(claims)
    claims["email_verified"] = str(claims.get("email_verified")).lower() == "true"
    return claims


def tokeninfo(token):  # pragma: no cover - network
    """Ask Google to decode and check an ID token's signature and expiry."""
    url = ("https://oauth2.googleapis.com/tokeninfo?id_token="
           + urllib.parse.quote(str(token), safe=""))
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            return json.load(resp)
    except (OSError, ValueError):
        # Google answers 400 for an expired, forged or malformed token
        raise AuthError("Google could not verify this sign-in")


def google_verifier(token, client_id=None, fetch=None):
    """The production verifier: Google's claims, checked against our apps."""
    client_id = _as_ids(client_id) or allowed_client_ids()
    if not client_id:
        raise AuthError("GOOGLE_CLIENT_ID is not configured")
    return google_claims_ok((fetch or tokeninfo)(token), client_id)


def verify_token(token, verifier=None):
    """Turn a Google ID token into an IITGN identity, or refuse.

    `verifier` is injected in tests; in production it is `google_verifier`.
    """
    if not token:
        raise AuthError("missing token")
    claims = (verifier or google_verifier)(token)
    if not identity_allowed(claims):
        raise AuthError("not a verified IITGN account")
    return {"email": claims["email"].lower(), "name": claims.get("name", "")}
