"""OAuth 2.0 device flow: funziona anche da un'app raggiungibile solo in rete locale."""

import logging
import threading
import time

import httpx

log = logging.getLogger(__name__)

SCOPE = "https://www.googleapis.com/auth/youtube"
DEVICE_URL = "https://oauth2.googleapis.com/device/code"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"


class AuthError(Exception):
    """L'account va collegato (o ricollegato)."""


class GoogleAuth:
    def __init__(self, cfg, db, http=None):
        self.cfg, self.db = cfg, db
        self.http = http or httpx.Client(timeout=20)
        self.lock = threading.Lock()

    @property
    def configured(self):
        return bool(self.cfg.google_client_id and self.cfg.google_client_secret)

    @property
    def connected(self):
        return bool((self.db.get("token") or {}).get("refresh_token"))

    def start(self):
        r = self.http.post(DEVICE_URL, data={"client_id": self.cfg.google_client_id, "scope": SCOPE})
        body = _json(r)
        if r.status_code != 200:
            raise AuthError(f"Google ha rifiutato la richiesta: {_reason(body, r)}")
        flow = {
            "device_code": body["device_code"],
            "user_code": body["user_code"],
            "url": body.get("verification_url") or body.get("verification_uri"),
            "interval": int(body.get("interval", 5)),
            "expires_at": time.time() + int(body["expires_in"]),
            "next_poll": 0,
        }
        self.db.set("device", flow)
        return flow

    def poll(self):
        """Restituisce il flusso in attesa, oppure None quando l'account è collegato."""
        with self.lock:
            flow = self.db.get("device")
            if not flow:
                if self.connected:
                    return None
                raise AuthError("Nessun collegamento in corso.")
            now = time.time()
            if now > flow["expires_at"]:
                self.db.delete("device")
                raise AuthError("Il codice è scaduto. Generane uno nuovo.")
            if now < flow["next_poll"]:
                return flow
            r = self.http.post(TOKEN_URL, data={
                "client_id": self.cfg.google_client_id,
                "client_secret": self.cfg.google_client_secret,
                "device_code": flow["device_code"],
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            })
            body = _json(r)
            if r.status_code == 200:
                self._forget_account()  # il nuovo account può essere diverso
                self._save(body)
                self.db.delete("device")
                return None
            if body.get("error") in ("authorization_pending", "slow_down"):
                flow["interval"] += 5 if body["error"] == "slow_down" else 0
                flow["next_poll"] = now + flow["interval"]
                self.db.set("device", flow)
                return flow
            self.db.delete("device")
            if body.get("error") == "access_denied":
                raise AuthError("Hai negato l'accesso. Riprova quando vuoi.")
            raise AuthError(f"Collegamento non riuscito: {_reason(body, r)}")

    def token(self, force=False):
        with self.lock:
            t = self.db.get("token") or {}
            if not t.get("refresh_token"):
                raise AuthError("Collega il tuo account Google.")
            if not force and t.get("expires_at", 0) > time.time() + 60:
                return t["access_token"]
            r = self.http.post(TOKEN_URL, data={
                "client_id": self.cfg.google_client_id,
                "client_secret": self.cfg.google_client_secret,
                "refresh_token": t["refresh_token"],
                "grant_type": "refresh_token",
            })
            body = _json(r)
            if r.status_code == 200:
                return self._save(body, t["refresh_token"])
            if body.get("error") == "invalid_grant":
                self._forget_account()
                raise AuthError("L'accesso a Google è scaduto o è stato revocato: ricollega l'account.")
            raise RuntimeError(f"Google non ha rinnovato l'accesso: {_reason(body, r)}")

    def disconnect(self):
        with self.lock:  # un rinnovo in corso non deve riscrivere il token dopo l'uscita
            refresh = (self.db.get("token") or {}).get("refresh_token")
            self._forget_account()
            self.db.delete("device")
        if not refresh:
            return
        try:
            self.http.post(REVOKE_URL, data={"token": refresh}).raise_for_status()
        except httpx.HTTPError as e:
            log.warning("Revoca non riuscita (%s): togli l'accesso da https://myaccount.google.com/permissions",
                        type(e).__name__)

    def _forget_account(self):
        for key in ("token", "account", "playlists", "playlists_used"):
            self.db.delete(key)

    def _save(self, body, refresh=None):
        self.db.set("token", {
            "access_token": body["access_token"],
            "refresh_token": body.get("refresh_token") or refresh,
            "expires_at": time.time() + int(body.get("expires_in", 3600)),
        })
        return body["access_token"]


def _json(r):
    try:
        body = r.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _reason(body, r):
    return body.get("error_description") or body.get("error") or f"HTTP {r.status_code}"
