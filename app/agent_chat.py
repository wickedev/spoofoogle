"""Text chat for dashboard clients, sharing the voice assistant's tools and backend.

Speaker-bound timers and music are skipped: a chat has no originating speaker.
"""
import json,logging,threading
from pathlib import Path
from conversation_memory import ConversationMemory

MAX_CHARS=2000
_memory=ConversationMemory(max_turns=4,idle_timeout=300)
_turn=threading.Lock()

class ChatError(Exception):
    def __init__(self,code,status=400):super().__init__(code);self.code=code;self.status=status

def _backend(root):
    try:return json.loads((Path(root)/'assistant_backend.json').read_text(encoding='utf-8-sig')).get('backend','deepseek')
    except FileNotFoundError:return 'deepseek'

def prepare(root):
    """Start the persistent agent early, so its warmup does not consume the first turn's budget."""
    if _backend(root)=='codex':
        from codex_session import warm
        warm()
    return {'ready':True}

def _route(question,history,root):
    from user_memory import try_memory_command
    response=try_memory_command(question)
    if response is not None:return response
    from google_home_catalog import try_fast_command
    response=try_fast_command(question)
    if response is not None:return response
    from ha_local_assist import handle
    response=handle(question,history=history,root=root,outcome={})
    if response is not None:return response
    backend=_backend(root)
    if backend=='codex':
        from codex_session import get_session
        get_session()  # Finish warmup outside the bounded turn.
        from codex_backend import answer
        return answer(question,history=history)
    if backend not in ('openai','deepseek'):raise ValueError('Unknown assistant backend')
    from openai_api_backend import answer
    return answer(question,history=history,backend=backend)

def ask(data,root):
    if set(data)!={'text'} or not isinstance(data['text'],str):raise ChatError('chat_invalid')
    question=data['text'].strip()
    if not 0<len(question)<=MAX_CHARS:raise ChatError('chat_invalid')
    if not _turn.acquire(blocking=False):raise ChatError('chat_busy',409)
    try:
        reply=_route(question,_memory.messages(),Path(root))
        if not isinstance(reply,str) or not reply.strip():raise RuntimeError('Empty reply')
        _memory.add(question,reply)
        return {'reply':reply}
    except Exception as error:
        # Never retry or log the text: a tool action may already have run.
        logging.error('[agent-chat] failed type=%s',type(error).__name__)
        raise ChatError('chat_failed',502) from None
    finally:_turn.release()

def _voice_root(root):
    """Configuration of the speaker in use, so its voice override applies here too."""
    from speaker_registry import speakers
    items=speakers(root)
    chosen=next((s for s in items if s.get('status')=='active'),items[0] if items else None)
    if chosen and chosen['speaker_id']!='primary':
        folder=Path(root).parent/'runtime/speaker_configs'/chosen['speaker_id']/'app'
        if (folder/'speech_preferences.json').is_file():return folder
    return Path(root)

def speech(data,root):
    """The reply as WAV, in the voice and speed the speaker uses."""
    if set(data)!={'text'} or not isinstance(data['text'],str) or not 0<len(data['text'].strip())<=12000:raise ChatError('chat_invalid')
    try:
        from speech_preferences import load
        from voice_catalog import voice_info
        settings=load(_voice_root(root));voice_id=settings['piper_voice'];speed=settings['piper_speed']
        info=voice_info(voice_id,root,require_installed=True)
        if info.get('engine')=='edge_tts':
            from edge_tts_helper import synthesize_wav_bytes
            return synthesize_wav_bytes(data['text'],info['edge_voice'],speed=speed)
        import io,wave
        from piper import PiperVoice,SynthesisConfig
        buffer=io.BytesIO()
        with wave.open(buffer,'wb') as output:
            PiperVoice.load(str(Path(root).parent/'models/piper'/(voice_id+'.onnx'))).synthesize_wav(data['text'],output,syn_config=SynthesisConfig(length_scale=1.0/speed))
        return buffer.getvalue()
    except Exception as error:
        logging.error('[agent-chat] speech failed type=%s',type(error).__name__)
        raise ChatError('speech_failed',502) from None

def reset(root):
    if not _turn.acquire(blocking=False):raise ChatError('chat_busy',409)
    try:
        _memory.clear()
        if _backend(root)=='codex':
            from codex_session import clear_context
            clear_context()
        return {'ok':True}
    finally:_turn.release()
