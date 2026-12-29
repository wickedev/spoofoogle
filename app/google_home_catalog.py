"""Dynamic Google Home device catalog fetched from google_home_mcp.json (Streamable HTTP MCP).

Caches room/device names in memory with background refresh so both Whisper STT
prompts and AI prompts always stay in sync with Google Home without manual edits.
"""
import json
import logging
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TTL_SECONDS = 600

_LOCK = threading.Lock()
_CACHE = {'devices': [], 'updated': 0.0, 'refreshing': False}


def _config_url():
    for candidate in (ROOT / 'google_home_mcp.json', ROOT.parent / 'google_home_mcp.json', Path.home() / 'spoofoogle/app/google_home_mcp.json'):
        try:
            if not candidate.is_file():
                continue
            data = json.loads(candidate.read_text(encoding='utf-8-sig'))
            url = str(data.get('url') or '').strip()
            if url and data.get('enabled') is not False:
                return url
        except (OSError, ValueError, TypeError):
            continue
    return None


def _parse_sse_or_json(raw):
    text = raw.decode('utf-8', 'ignore').strip()
    if not text:
        return {}
    if text.startswith('{'):
        return json.loads(text)
    for line in text.splitlines():
        if line.startswith('data:'):
            payload = line[5:].strip()
            if payload.startswith('{'):
                return json.loads(payload)
    return {}


def _mcp_post(url, body, session_id=None, timeout=15):
    headers = {
        'Content-Type': 'application/json',
        'Accept': 'application/json, text/event-stream',
    }
    if session_id:
        headers['Mcp-Session-Id'] = session_id
    req = urllib.request.Request(url, data=json.dumps(body).encode('utf-8'), headers=headers, method='POST')
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        sid = resp.headers.get('Mcp-Session-Id') or session_id
        data = _parse_sse_or_json(resp.read())
        return data, sid


def fetch_devices(timeout=15):
    url = _config_url()
    if not url:
        return []
    _, sid = _mcp_post(
        url,
        {
            'jsonrpc': '2.0',
            'id': 1,
            'method': 'initialize',
            'params': {
                'protocolVersion': '2025-03-26',
                'capabilities': {},
                'clientInfo': {'name': 'spoofoogle-catalog', 'version': '1'},
            },
        },
        timeout=timeout,
    )
    try:
        _mcp_post(url, {'jsonrpc': '2.0', 'method': 'notifications/initialized', 'params': {}}, session_id=sid, timeout=5)
    except Exception:
        pass
    resp, _ = _mcp_post(
        url,
        {
            'jsonrpc': '2.0',
            'id': 2,
            'method': 'tools/call',
            'params': {'name': 'list_devices', 'arguments': {}},
        },
        session_id=sid,
        timeout=timeout,
    )
    result = resp.get('result') or {}
    structured = result.get('structuredContent')
    if isinstance(structured, dict) and isinstance(structured.get('devices'), list):
        devices = structured['devices']
    else:
        devices = []
        for item in result.get('content') or []:
            if item.get('type') == 'text':
                try:
                    parsed = json.loads(item['text'])
                    if isinstance(parsed, dict) and isinstance(parsed.get('devices'), list):
                        devices = parsed['devices']
                        break
                except ValueError:
                    pass
    compact = []
    for d in devices:
        if not isinstance(d, dict) or not d.get('name'):
            continue
        compact.append({
            'id': d.get('id'),
            'name': d.get('name'),
            'room': d.get('room') or '',
            'type': d.get('type') or '',
            'online': d.get('online'),
        })
    return compact


def refresh_in_background(force=False):
    if not _config_url():
        return
    now = time.monotonic()
    with _LOCK:
        if _CACHE['refreshing']:
            return
        if not force and _CACHE['devices'] and (now - _CACHE['updated']) < TTL_SECONDS:
            return
        _CACHE['refreshing'] = True

    def _run():
        try:
            items = fetch_devices()
            with _LOCK:
                if items:
                    _CACHE['devices'] = items
                    _CACHE['updated'] = time.monotonic()
                    logging.info('[google-home-catalog] refreshed %s devices', len(items))
        except Exception:
            logging.debug('[google-home-catalog] refresh failed', exc_info=True)
        finally:
            with _LOCK:
                _CACHE['refreshing'] = False

    threading.Thread(target=_run, name='google-home-catalog-refresh', daemon=True).start()


def warm():
    refresh_in_background(force=True)


def devices():
    refresh_in_background()
    with _LOCK:
        return list(_CACHE['devices'])


def whisper_hint():
    items = devices()
    if not items:
        return ''
    rooms = list(dict.fromkeys(d['room'] for d in items if d.get('room')))
    names = list(dict.fromkeys(d['name'] for d in items if d.get('name')))
    parts = []
    if rooms:
        parts.append('방: ' + ', '.join(rooms))
    if names:
        parts.append('기기: ' + ', '.join(names))
    return '. '.join(parts)
