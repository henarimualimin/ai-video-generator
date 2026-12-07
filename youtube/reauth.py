"""Re-authorize a YouTube channel OAuth token (youtube.upload + youtube.readonly).

Dua langkah (dipisah karena kode otorisasi datang dari HP the creator):
  1. gen:      buat authorization URL baru, simpan state+code_verifier (0600), cetak URL.
  2. exchange: `reauth.py exchange <KODE>` — tukar kode jadi token.json baru (0600).

Pakai venv youtube-uploader (google-auth-oauthlib sudah terpasang).
NEVER print the contents of client_secret.json / token.json / auth codes to logs or chat.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CLIENT_SECRET = os.path.join(HERE, "client_secret.json")
TOKEN_FILE = os.path.join(HERE, "token.json")
FLOW_STATE = os.path.join(HERE, "oauth_flow_state.json")

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]


def _save_json_0600(path, data):
    with open(path, "w") as f:
        json.dump(data, f, indent=1)
    os.chmod(path, 0o600)


def gen():
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(CLIENT_SECRET, SCOPES)
    # redirect_uri HARUS eksplisit: client Desktop ini terdaftar dengan
    # http://localhost (lihat client_secret.json). Tanpa ini Google menolak
    # dengan Error 400 "Missing required parameter: redirect_uri".
    flow.redirect_uri = "http://localhost"
    auth_url, state = flow.authorization_url(
        access_type="offline", include_granted_scopes="true", prompt="consent"
    )
    _save_json_0600(
        FLOW_STATE,
        {
            "state": state,
            "code_verifier": flow.code_verifier,
            "auth_url": auth_url,
            "redirect_uri": flow.redirect_uri,
        },
    )
    print("AUTH_URL=" + auth_url)
    print("FLOW_STATE_SAVED=" + FLOW_STATE)


def exchange(code):
    from google_auth_oauthlib.flow import InstalledAppFlow

    with open(FLOW_STATE) as f:
        saved = json.load(f)
    flow = InstalledAppFlow.from_client_secrets_file(CLIENT_SECRET, SCOPES)
    flow.code_verifier = saved["code_verifier"]
    # redirect_uri HARUS sama persis dengan saat authorization_url dibuat,
    # kalau tidak Google menolak exchange dengan "Missing parameter: redirect_uri".
    flow.redirect_uri = saved.get("redirect_uri") or "http://localhost"
    flow.fetch_token(code=code.strip())
    creds = flow.credentials
    _save_json_0600(TOKEN_FILE, json.loads(creds.to_json()))
    print("TOKEN_SAVED=" + TOKEN_FILE)
    print("SCOPES=" + ",".join(creds.scopes or []))
    print("HAS_REFRESH_TOKEN=" + str(bool(creds.refresh_token)))
    print("EXPIRY=" + str(creds.expiry))


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "gen":
        gen()
    elif len(sys.argv) >= 3 and sys.argv[1] == "exchange":
        exchange(sys.argv[2])
    else:
        print("usage: reauth.py gen | reauth.py exchange <CODE>", file=sys.stderr)
        sys.exit(2)
