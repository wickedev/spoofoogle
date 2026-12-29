"""Persistent long-term user memory for Spoofoogle voice assistant.

Allows saving, listing, and forgetting personal facts via instant voice commands
("기억해 둬 ...", "뭐 기억하고 있어?", "... 기억 지워줘") and injects saved memories
into every AI prompt so the assistant remembers people, preferences, and context.
"""
from datetime import datetime
import json
import os
from pathlib import Path
import re
import threading

_LOCK = threading.Lock()
_MAX_MEMORIES = 60

_SAVE_PATTERNS = (
    re.compile(r'^(?:이거|이\s*내용|다음\s*내용)?\s*(?:좀\s*)?(?:기억해\s*(?:둬|두어|줘|놓아|놔)|메모해\s*(?:둬|줘))[,:\s]*(.+)$'),
    re.compile(r'^(.+?)(?:이라고|라고|라는\s*거|라는\s*걸|라는\s*사실을?)?\s*(?:좀\s*)?(?:기억해\s*(?:둬|두어|줘|놓아|놔)|메모해\s*(?:둬|줘))[\.\?!]?$'),
)

_LIST_PATTERNS = (
    re.compile(r'^(?:내\s*)?(?:기억|메모)\s*(?:목록|리스트)?\s*(?:알려\s*줘|읽어\s*줘|보여\s*줘|뭐\s*있어)[\.\?!]?$'),
    re.compile(r'^(?:나에\s*대해\s*)?(?:뭐|무엇을?|뭘)\s*기억하고\s*있(?:어|니|나요|습니까)[\.\?!]?$'),
)

_FORGET_PATTERNS = (
    re.compile(r'^(.+?)\s*(?:에\s*대한\s*)?(?:기억|메모)\s*(?:지워\s*줘|삭제해\s*줘|잊어\s*줘|잊어)[\.\?!]?$'),
    re.compile(r'^(?:기억|메모)(?:에서)?\s*(.+?)\s*(?:지워\s*줘|삭제해\s*줘|빼\s*줘)[\.\?!]?$'),
)


def _memory_path():
    env_path = os.environ.get('SPOOFOOGLE_MEMORY_PATH')
    if env_path:
        return Path(env_path)
    runtime_dir = Path.home() / 'spoofoogle' / 'runtime'
    if runtime_dir.is_dir():
        return runtime_dir / 'user_memory.json'
    return Path(__file__).parent / 'user_memory.json'


def _read_entries():
    path = _memory_path()
    try:
        if not path.is_file():
            return []
        data = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict) and str(item.get('text') or '').strip()]
    except (OSError, ValueError):
        pass
    return []


def _write_entries(entries):
    path = _memory_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(entries[-_MAX_MEMORIES:], ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def load_memories():
    with _LOCK:
        return [str(item['text']).strip() for item in _read_entries()]


def add_memory(note):
    clean = re.sub(r'\s+', ' ', str(note or '')).strip(' .,!?"\'')
    if not clean:
        return None
    with _LOCK:
        entries = _read_entries()
        entries = [item for item in entries if str(item.get('text', '')).strip().lower() != clean.lower()]
        entries.append({'text': clean, 'saved_at': datetime.now().isoformat(timespec='seconds')})
        _write_entries(entries)
    return clean


def remove_memory(query):
    target = re.sub(r'\s+', ' ', str(query or '')).strip(' .,!?"\'')
    if not target:
        return []
    tokens = [tok for tok in target.lower().split() if len(tok) >= 1]
    with _LOCK:
        entries = _read_entries()
        kept = []
        removed = []
        for item in entries:
            text = str(item.get('text') or '').strip()
            lowered = text.lower()
            if target.lower() in lowered or (tokens and all(tok in lowered for tok in tokens)):
                removed.append(text)
            else:
                kept.append(item)
        if removed:
            _write_entries(kept)
    return removed


def match_memory_command(question):
    text = re.sub(r'\s+', ' ', str(question or '')).strip()
    if not text:
        return None
    for pat in _LIST_PATTERNS:
        if pat.match(text):
            return ('list', '')
    for pat in _FORGET_PATTERNS:
        m = pat.match(text)
        if m:
            query = m.group(1).strip(' .,!?"\'')
            if query:
                return ('forget', query)
    for pat in _SAVE_PATTERNS:
        m = pat.match(text)
        if m:
            note = m.group(1).strip(' .,!?"\'')
            if len(note) >= 2:
                return ('save', note)
    return None


def try_memory_command(question):
    matched = match_memory_command(question)
    if matched is None:
        return None
    action, payload = matched
    if action == 'save':
        saved = add_memory(payload)
        if saved:
            return f'알겠어요. "{saved}" 기억해 둘게요.'
        return None
    if action == 'list':
        memories = load_memories()
        if not memories:
            return '아직 따로 기억해 둔 내용이 없어요. 기억해 둬라고 말씀하시면 저장해 둘게요.'
        preview = ', '.join(memories[-5:])
        if len(memories) > 5:
            return f'총 {len(memories)}개를 기억하고 있어요. 최근 내용은 {preview}입니다.'
        return f'기억하고 있는 내용은 {preview}입니다.'
    if action == 'forget':
        removed = remove_memory(payload)
        if not removed:
            return f'"{payload}"와 관련된 기억을 찾지 못했어요.'
        if len(removed) == 1:
            return f'"{removed[0]}" 기억을 지웠어요.'
        return f'관련된 기억 {len(removed)}개를 지웠어요.'
    return None
