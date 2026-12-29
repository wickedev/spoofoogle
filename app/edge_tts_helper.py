"""Microsoft Edge Neural TTS synthesis decoded to mono PCM WAV or float32 via PyAV."""
import asyncio
import io
import wave
import av
import numpy as np


def _rate_str(speed):
    pct = int(round((float(speed) - 1.0) * 100))
    return f'+{pct}%' if pct >= 0 else f'{pct}%'


async def _fetch_mp3(text, edge_voice, speed=1.0):
    import edge_tts
    communicate = edge_tts.Communicate(text, voice=edge_voice, rate=_rate_str(speed))
    chunks = []
    async for chunk in communicate.stream():
        if chunk.get('type') == 'audio' and chunk.get('data'):
            chunks.append(chunk['data'])
    data = b''.join(chunks)
    if not data:
        raise RuntimeError('Edge TTS returned no audio data')
    return data


def _run_coro(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def synthesize_pcm(text, edge_voice, speed=1.0, sample_rate=24000):
    mp3_bytes = _run_coro(_fetch_mp3(text, edge_voice, speed=speed))
    resampler = av.audio.resampler.AudioResampler(format='s16', layout='mono', rate=sample_rate)
    frames = []
    with av.open(io.BytesIO(mp3_bytes), format='mp3') as container:
        for frame in container.decode(audio=0):
            for resampled in resampler.resample(frame):
                frames.append(resampled.to_ndarray().reshape(-1))
        for resampled in resampler.resample(None):
            frames.append(resampled.to_ndarray().reshape(-1))
    if not frames:
        raise RuntimeError('Edge TTS audio decode produced no samples')
    pcm = np.concatenate(frames).astype(np.int16)
    return pcm, sample_rate


def synthesize_wav_bytes(text, edge_voice, speed=1.0):
    pcm, sample_rate = synthesize_pcm(text, edge_voice, speed=speed)
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm.tobytes())
    return buffer.getvalue()


def synthesize_wav_file(text, edge_voice, output_path, speed=1.0):
    data = synthesize_wav_bytes(text, edge_voice, speed=speed)
    with open(output_path, 'wb') as out:
        out.write(data)


def synthesize_float_array(text, edge_voice, speed=1.0):
    pcm, sample_rate = synthesize_pcm(text, edge_voice, speed=speed)
    return (pcm.astype(np.float32) / 32768.0), sample_rate
