"""Instant cached filler phrases for streamed responses before slow AI/action work."""
import logging
import threading
import numpy as np


KO_FILLERS = {
    'weather': '날씨를 확인해 볼게요.',
    'time': '시간을 확인해 볼게요.',
    'timer': '타이머를 확인해 볼게요.',
    'action': '바로 처리해 볼게요.',
    'general': '잠시만요, 확인해 볼게요.',
}

EN_FILLERS = {
    'weather': 'Let me check the weather.',
    'time': 'Let me check the time.',
    'timer': 'Let me check your timer.',
    'action': 'On it, one moment.',
    'general': 'One moment, let me check.',
}

_CACHE_LOCK = threading.Lock()
_CACHE = {}


def pick_filler(question, language='ko'):
    text = (question or '').strip().lower()
    table = KO_FILLERS if language == 'ko' else EN_FILLERS
    if any(k in text for k in ('날씨', '기온', '온도', '미세먼지', '비 ', '비가', '비오', '눈 ', 'weather', 'forecast', 'rain')):
        return table['weather']
    if any(k in text for k in ('몇 시', '몇시', '시간', '며칠', '요일', 'what time', 'date')):
        return table['time']
    if any(k in text for k in ('타이머', '알람', 'timer', 'alarm')):
        return table['timer']
    if any(k in text for k in ('켜', '꺼', '볼륨', '소리', '조명', '불 ', '티비', 'tv', '에어컨', '보일러', '음악', '틀어', '멈춰', 'turn on', 'turn off', 'volume', 'play')):
        return table['action']
    return table['general']


def get_filler_chunk(worker, phrase, voice_id, speed=1.0):
    key = (voice_id, round(float(speed), 2), phrase)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
    if cached is not None:
        return cached
    chunks = list(worker.chunks(phrase))
    if not chunks:
        return None
    rate = chunks[0][1]
    pcm = np.concatenate([np.asarray(c[0], dtype=np.float32) for c in chunks])
    result = (pcm, rate)
    with _CACHE_LOCK:
        if len(_CACHE) > 32:
            _CACHE.clear()
        _CACHE[key] = result
    return result


def warm_fillers(worker, language='ko', voice_id=None, speed=1.0):
    table = KO_FILLERS if language == 'ko' else EN_FILLERS
    def _run():
        for phrase in table.values():
            try:
                get_filler_chunk(worker, phrase, voice_id, speed=speed)
            except Exception:
                logging.debug('[filler] warm skipped for %s', phrase, exc_info=True)
                return
    threading.Thread(target=_run, name='filler-prewarm', daemon=True).start()
