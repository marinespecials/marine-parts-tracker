"""Google Drive upload for the scan inbox, with plain HTTPS calls (no extra Google libraries).

Setup (once): a Google Cloud OAuth client of type "Web application" whose redirect URI is
https://<site>/scans/drive/callback/ ; its id and secret go in the environment as GOOGLE_CLIENT_ID and
GOOGLE_CLIENT_SECRET. The permission asked for is 'drive.file': the app sees only what it created."""
import json
import secrets
import urllib.error
import urllib.parse
import urllib.request
import uuid

from django.conf import settings
from django.core.cache import cache

from .models import DriveConnection, DriveFolder

AUTH_URL = 'https://accounts.google.com/o/oauth2/v2/auth'
TOKEN_URL = 'https://oauth2.googleapis.com/token'
REVOKE_URL = 'https://oauth2.googleapis.com/revoke'
API = 'https://www.googleapis.com/drive/v3'
UPLOAD = 'https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id,webViewLink'
SCOPE = 'https://www.googleapis.com/auth/drive.file'
FOLDER_MIME = 'application/vnd.google-apps.folder'
ROOT_NAME = 'Marine Specials - Σαρώσεις'
TOKEN_CACHE_KEY = 'scans_drive_access_token'
TIMEOUT = 20


class DriveError(Exception):
    pass


def configured():
    return bool(settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET)


def connection():
    return DriveConnection.objects.order_by('-connected_at').first()


def _request(url, data=None, headers=None, method=None):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            body = resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:300].decode('utf-8', 'replace')
        raise DriveError(f'Google answered {exc.code}: {detail}') from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise DriveError(f'Could not reach Google: {exc}') from exc
    return json.loads(body or b'{}')


def _form(url, fields):
    return _request(url, urllib.parse.urlencode(fields).encode(),
                    {'Content-Type': 'application/x-www-form-urlencoded'}, 'POST')


# ---------- connecting ----------

def auth_url(redirect_uri):
    """Where to send the user to allow access; returns (url, state)."""
    state = secrets.token_urlsafe(24)
    query = urllib.parse.urlencode({
        'client_id': settings.GOOGLE_CLIENT_ID, 'redirect_uri': redirect_uri, 'response_type': 'code',
        'scope': SCOPE, 'access_type': 'offline', 'prompt': 'consent', 'include_granted_scopes': 'false',
        'state': state})
    return f'{AUTH_URL}?{query}', state


def finish_connect(code, redirect_uri, user):
    tokens = _form(TOKEN_URL, {
        'code': code, 'client_id': settings.GOOGLE_CLIENT_ID, 'client_secret': settings.GOOGLE_CLIENT_SECRET,
        'redirect_uri': redirect_uri, 'grant_type': 'authorization_code'})
    if not tokens.get('refresh_token'):
        raise DriveError('Google did not give lasting access. Try connecting again.')
    DriveConnection.objects.all().delete()
    DriveFolder.objects.all().delete()  # folders of another account are not reachable
    conn = DriveConnection.objects.create(refresh_token=tokens['refresh_token'], connected_by=user)
    cache.set(TOKEN_CACHE_KEY, tokens['access_token'], max(60, int(tokens.get('expires_in', 3600)) - 120))
    try:
        about = _request(f'{API}/about?fields=user(emailAddress)', headers=_auth())
        conn.email = about.get('user', {}).get('emailAddress', '')[:255]
        conn.save(update_fields=['email'])
    except DriveError:
        pass
    return conn


def disconnect():
    conn = connection()
    if conn:
        try:
            _form(REVOKE_URL, {'token': conn.refresh_token})
        except DriveError:
            pass
    DriveConnection.objects.all().delete()
    DriveFolder.objects.all().delete()
    cache.delete(TOKEN_CACHE_KEY)


def _auth():
    token = cache.get(TOKEN_CACHE_KEY)
    if not token:
        conn = connection()
        if not conn:
            raise DriveError('Google Drive is not connected.')
        tokens = _form(TOKEN_URL, {
            'refresh_token': conn.refresh_token, 'client_id': settings.GOOGLE_CLIENT_ID,
            'client_secret': settings.GOOGLE_CLIENT_SECRET, 'grant_type': 'refresh_token'})
        token = tokens['access_token']
        cache.set(TOKEN_CACHE_KEY, token, max(60, int(tokens.get('expires_in', 3600)) - 120))
    return {'Authorization': f'Bearer {token}'}


# ---------- folders and files ----------

def _q(value):
    return value.replace('\\', '\\\\').replace("'", "\\'")


def _folder(name, parent_id, path):
    known = DriveFolder.objects.filter(path=path).first()
    if known:
        return known.folder_id
    parent = parent_id or 'root'
    q = f"name='{_q(name)}' and mimeType='{FOLDER_MIME}' and '{parent}' in parents and trashed=false"
    found = _request(f'{API}/files?' + urllib.parse.urlencode({'q': q, 'fields': 'files(id)', 'pageSize': 1}),
                     headers=_auth()).get('files', [])
    if found:
        folder_id = found[0]['id']
    else:
        meta = {'name': name, 'mimeType': FOLDER_MIME}
        if parent_id:
            meta['parents'] = [parent_id]
        folder_id = _request(f'{API}/files?fields=id', json.dumps(meta).encode(),
                             {**_auth(), 'Content-Type': 'application/json'}, 'POST')['id']
    DriveFolder.objects.update_or_create(path=path, defaults={'folder_id': folder_id})
    return folder_id


def folder_for(parts):
    """Make (or find) ROOT_NAME / parts[0] / parts[1] ... and return the last folder's id."""
    path, parent = ROOT_NAME, _folder(ROOT_NAME, None, ROOT_NAME)
    for part in parts:
        path = f'{path}/{part}'
        parent = _folder(part, parent, path)
    return parent


def upload_pdf(name, data, folder_id):
    """Returns (file id, link to open it)."""
    boundary = uuid.uuid4().hex
    meta = json.dumps({'name': name, 'parents': [folder_id], 'mimeType': 'application/pdf'})
    body = (f'--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{meta}\r\n'
            f'--{boundary}\r\nContent-Type: application/pdf\r\n\r\n').encode() + data + f'\r\n--{boundary}--'.encode()
    res = _request(UPLOAD, body, {**_auth(), 'Content-Type': f'multipart/related; boundary={boundary}'}, 'POST')
    return res['id'], res.get('webViewLink') or f'https://drive.google.com/file/d/{res["id"]}/view'
