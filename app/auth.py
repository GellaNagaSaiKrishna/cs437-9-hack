"""Google sign-in, restricted to verified IITGN accounts (SPEC T1).

The network call that exchanges a Google token is deliberately separated from
the rule that decides who is allowed. `identity_allowed` is pure and is what
the tests exercise; `verify_token` is the thin integration seam and is the only
part that needs real credentials.
"""
import os

DOMAIN = "iitgn.ac.in"
SUFFIX = "@" + DOMAIN


class AuthError(Exception):
    pass


def identity_allowed(claims):
    """True only for a verified email in exactly the IITGN domain.

    Rejects other domains, unverified emails, missing fields, and lookalikes
    such as `iitgn.ac.in.evil.com` or `xiitgn.ac.in` - the suffix check alone
    is not enough, so the domain part is compared exactly.
    """
    if not isinstance(claims, dict):
        return False
    if claims.get("email_verified") is not True:
        return False
    email = claims.get("email")
    if not isinstance(email, str) or email.count("@") != 1:
        return False
    local, _, domain = email.partition("@")
    if not local:
        return False
    return domain.lower() == DOMAIN


def verify_token(token, verifier=None):
    """Exchange a Google ID token for claims, then apply the domain rule.

    `verifier` is injected in tests. In production it would call Google's
    tokeninfo endpoint with the client id from the environment; the client id
    and secret live in .env, which .gitignore lists.
    """
    if not token:
        raise AuthError("missing token")
    if verifier is None:
        verifier = _google_verifier
    claims = verifier(token)
    if not identity_allowed(claims):
        raise AuthError("not a verified IITGN account")
    return {"email": claims["email"].lower(), "name": claims.get("name", "")}


def _google_verifier(token):  # pragma: no cover - needs real credentials
    client_id = os.environ.get("GOOGLE_CLIENT_ID")
    if not client_id:
        raise AuthError("GOOGLE_CLIENT_ID is not configured")
    import json
    import urllib.parse
    import urllib.request
    url = ("https://oauth2.googleapis.com/tokeninfo?id_token="
           + urllib.parse.quote(str(token), safe=""))
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            claims = json.load(resp)
    except (OSError, ValueError):
        # Google answers 400 for an expired, forged or malformed token
        raise AuthError("Google could not verify this sign-in")
    if claims.get("aud") != client_id:
        raise AuthError("token was not issued for this app")
    # Google returns these as strings
    claims["email_verified"] = str(claims.get("email_verified")).lower() == "true"
    return claims
