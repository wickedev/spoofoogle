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


def _config_data():
    for candidate in (ROOT / 'google_home_mcp.json', ROOT.parent / 'google_home_mcp.json', Path.home() / 'spoofoogle/app/google_home_mcp.json'):
        try:
            if not candidate.is_file():
                continue
            data = json.loads(candidate.read_text(encoding='utf-8-sig'))
            if isinstance(data, dict) and data.get('enabled') is not False:
                return data
        except (OSError, ValueError, TypeError):
            continue
    return {}


def _config_url():
    url = str(_config_data().get('url') or '').strip()
    return url or None


def send_wol(mac_address, broadcast='192.168.0.255'):
    import socket
    hex_mac = mac_address.replace(':', '').replace('-', '').strip()
    if len(hex_mac) != 12:
        return False
    packet = b'\xff' * 6 + bytes.fromhex(hex_mac) * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for target in (broadcast, '255.255.255.255'):
            try:
                sock.sendto(packet, (target, 9))
            except OSError:
                pass
    return True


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


def _extra_server_url(server_name):
    for item in _config_data().get('extra_servers') or []:
        if isinstance(item, dict) and item.get('enabled') is not False and item.get('name') == server_name:
            url = str(item.get('url') or '').strip()
            if url:
                return url
    return None


def call_mcp_tool(url, tool_name, arguments, timeout=15):
    if not url:
        return None
    _, sid = _mcp_post(
        url,
        {
            'jsonrpc': '2.0',
            'id': 1,
            'method': 'initialize',
            'params': {
                'protocolVersion': '2025-03-26',
                'capabilities': {},
                'clientInfo': {'name': 'spoofoogle-fastpath', 'version': '1'},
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
            'params': {'name': tool_name, 'arguments': arguments},
        },
        session_id=sid,
        timeout=timeout,
    )
    result = resp.get('result') or {}
    structured = result.get('structuredContent')
    if isinstance(structured, dict):
        return structured
    for item in result.get('content') or []:
        if item.get('type') == 'text':
            try:
                parsed = json.loads(item['text'])
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                pass
    return None


def call_control(device_name, command, value, timeout=15):
    return call_mcp_tool(_config_url(), 'control_device', {'device': device_name, 'command': command, 'value': value}, timeout=timeout)


def _norm(text):
    import re
    return re.sub(r'[^0-9a-zA-Z가-힣]+', '', (text or '').lower())


def match_fast_command(question):
    """Match unambiguous single-device Korean power/volume commands against live devices."""
    import re
    text = (question or '').strip()
    if not text or len(text) > 40:
        return None
    # Skip multi-clause or conditional utterances; let GPT handle those.
    if any(sep in text for sep in ('그리고', '하고', '그다음', '이랑', '랑 ', '후에', '전에', '만약', '?')):
        return None
    items = [d for d in devices() if d.get('online') is not False and d.get('name')]
    if not items:
        return None

    clean = re.sub(r'[.!,]+$', '', text).strip()

    # Mac screen fast-path: "맥 화면 꺼/켜/깨워/잠가", "맥 모니터 꺼/켜", "모니터 꺼/켜"
    if _extra_server_url('mac-screen'):
        m_mac = re.fullmatch(
            r'(?:(?:맥|맥미니|맥 미니|맥북|컴퓨터)\s*(?:화면|모니터|디스플레이)?|(?:모니터|화면|디스플레이))(?:을|를)?\s*(?:좀\s*)?(꺼|꺼줘|꺼 줘|꺼주세요|꺼 주세요|끄기|켜|켜줘|켜 줘|켜주세요|켜 주세요|켜기|깨워|깨워줘|깨워 줘|잠가|잠가줘|잠가 줘|잠가주세요|잠금)',
            clean,
        )
        if m_mac:
            v = m_mac.group(1)
            if v.startswith(('꺼', '끄')):
                return ('mac-screen', 'mac_display_power', {'action': 'sleep'}, '맥 화면을 껐습니다.')
            if v.startswith(('켜', '깨')):
                return ('mac-screen', 'mac_display_power', {'action': 'wake'}, '맥 화면을 켰습니다.')
            if v.startswith('잠'):
                return ('mac-screen', 'mac_display_power', {'action': 'lock'}, '맥 화면을 잠갔습니다.')

    # All-lights on/off: "조명 전부 켜/꺼", "불 다 켜/꺼", "모든 조명 켜/꺼", "전부 켜"
    m_lights = re.fullmatch(
        r'(?:(?:모든|전체|전부|다)\s*(?:불|조명)(?:을|를)?|(?:불|조명)(?:을|를)?\s*(?:전부|모두|다|전체))\s*(켜|켜줘|켜 줘|켜기|꺼|꺼줘|꺼 줘|끄기)|(?:전부|모두|다|전체)\s*(켜|켜줘|켜 줘|켜기)',
        clean,
    )
    if m_lights:
        verb = m_lights.group(1) or m_lights.group(2)
        turn_on = verb.startswith('켜')
        targets = [d['name'] for d in items if d.get('type') in ('LIGHT', 'SWITCH')]
        if targets:
            return (targets, 'power_all', turn_on, f"조명을 모두 {'켰습니다' if turn_on else '껐습니다'}.")

    # All-off shortcut: "전부 꺼 / 다 꺼 / 모두 꺼 / 전체 꺼" -> all lights/switches + TV
    if re.fullmatch(r'(?:전부|모두|다|전체)\s*(?:꺼|꺼줘|꺼 줘|끄기)', clean):
        targets = [
            d['name'] for d in items
            if d.get('type') in ('LIGHT', 'SWITCH') or _norm(d['name']) == 'tv'
        ]
        if targets:
            return (targets, 'power_all', False, '조명과 TV를 모두 껐습니다.')

    # Remote finder: "리모컨 찾아줘 / 어디 있어 / 울려줘 / 소리 꺼줘" -> 구글스트리머 locate
    if re.search(r'리모컨', clean):
        streamer = next((d for d in items if '스트리머' in d['name'] or 'streamer' in d['name'].lower()), None)
        if streamer is not None:
            if re.search(r'(찾아|찾기|어디|어딨|울려|벨|소리\s*내)', clean):
                return (streamer['name'], 'locate', True, '리모컨 벨을 울립니다.')
            if re.search(r'(멈춰|중지|꺼|조용|무음)', clean):
                return (streamer['name'], 'locate', False, '리모컨 벨을 껐습니다.')

    # Volume commands: "<target> 볼륨/소리 올려/내려/<num>"
    m_vol = re.fullmatch(r'(.+?)\s*(?:볼륨|소리)(?:을|를)?\s*(?:(\d+)(?:으로|로)?(?:\s*(?:맞춰|맞춰줘|설정|설정해줘|해줘|해))?|(올려|올려줘|키워|키워줘|높여|높여줘)|(내려|내려줘|줄여|줄여줘|낮춰|낮춰줘)|(음소거|꺼|꺼줘))', clean)
    if m_vol:
        raw_target, num, up, down, mute = m_vol.groups()
        dev = _resolve_target(raw_target, items)
        if dev is None:
            return None
        if num is not None:
            val = max(0, min(100, int(num)))
            return (dev['name'], 'volume', val, f"{dev['name']} 볼륨을 {val}로 설정했습니다.")
        if up:
            return (dev['name'], 'volume_change', 10, f"{dev['name']} 볼륨을 올렸습니다.")
        if down:
            return (dev['name'], 'volume_change', -10, f"{dev['name']} 볼륨을 내렸습니다.")
        if mute:
            return (dev['name'], 'mute', True, f"{dev['name']} 음소거했습니다.")

    # Power commands: "<target> (불) 켜/꺼"
    m_pwr = re.fullmatch(r'(.+?)(?:\s*(?:불|전원|조명))?(?:을|를)?\s*(켜|켜줘|켜 줘|켜기|틀어|틀어줘|꺼|꺼줘|꺼 줘|끄기)', clean)
    if m_pwr:
        raw_target, verb = m_pwr.groups()
        dev = _resolve_target(raw_target, items)
        if dev is None:
            return None
        turn_on = verb.startswith(('켜', '틀'))
        return (dev['name'], 'power', turn_on, f"{dev['name']} {'켰습니다' if turn_on else '껐습니다'}.")

    return None


def _resolve_target(raw_target, items):
    target = _norm(raw_target)
    if not target:
        return None
    if target in ('tv', '티비', '텔레비전'):
        exact_tv = [d for d in items if _norm(d['name']) == 'tv']
        if len(exact_tv) == 1:
            return exact_tv[0]
    exact = [d for d in items if _norm(d['name']) == target]
    if len(exact) == 1:
        return exact[0]
    # Strip trailing room prefix if user said "침실 천장등" -> matches "천장등" in room "침실"
    room_name = [d for d in items if _norm(d.get('room', '') + d['name']) == target]
    if len(room_name) == 1:
        return room_name[0]
    return None


def try_fast_command(question):
    matched = match_fast_command(question)
    if not matched:
        return None
    device_name, command, value, reply = matched
    started = time.monotonic()
    if device_name == 'mac-screen':
        url = _extra_server_url('mac-screen')
        try:
            res = call_mcp_tool(url, command, value)
        except Exception:
            logging.warning('[mac-screen-fastpath] failed: %s', value, exc_info=True)
            return None
        if isinstance(res, dict) and res.get('ok') is True:
            logging.info('[mac-screen-fastpath] %s %s ok in %.2fs', command, value, time.monotonic() - started)
            return reply
        return None
    if command == 'power_all' and isinstance(device_name, list):
        from concurrent.futures import ThreadPoolExecutor
        def _off(name):
            try:
                return call_control(name, 'power', value)
            except Exception:
                logging.warning('[google-home-fastpath] power_all failed for %s', name, exc_info=True)
                return None
        with ThreadPoolExecutor(max_workers=min(8, len(device_name))) as pool:
            results = list(pool.map(_off, device_name))
        ok_count = sum(1 for r in results if isinstance(r, dict) and r.get('ok') is True)
        logging.info('[google-home-fastpath] power_all (%s/%s ok) in %.2fs', ok_count, len(device_name), time.monotonic() - started)
        return reply if ok_count > 0 else None
    wol_sent = False
    if command == 'power' and value is True:
        wol_map = _config_data().get('wol_devices') or {}
        mac = wol_map.get(device_name) or wol_map.get(device_name.upper()) or wol_map.get(device_name.lower())
        if mac:
            wol_sent = send_wol(mac)
            logging.info('[google-home-fastpath] sent WoL to %s (%s)', device_name, mac)
    try:
        res = call_control(device_name, command, value)
    except Exception:
        logging.warning('[google-home-fastpath] control failed for %s', device_name, exc_info=True)
        return reply if wol_sent else None
    if isinstance(res, dict) and res.get('ok') is True:
        logging.info('[google-home-fastpath] %s %s=%s ok in %.2fs', device_name, command, value, time.monotonic() - started)
        return reply
    if wol_sent:
        return reply
    logging.info('[google-home-fastpath] fallback to AI for %s: %s', device_name, res)
    return None

