"""Optional PyTorch CUDA Whisper backend (openai-whisper) for GPU hosts like DGX Spark.

Falls back cleanly to faster-whisper CPU when CUDA or local GPU weights are absent.
"""
from dataclasses import dataclass
import logging
from pathlib import Path


@dataclass
class Segment:
    text: str
    start: float = 0.0
    end: float = 0.0
    avg_logprob: float = -0.2
    no_speech_prob: float = 0.01
    compression_ratio: float = 1.0


class TorchGpuWhisperModel:
    def __init__(self, weights_path):
        import torch
        import whisper

        self.device = 'cuda'
        self.model = whisper.load_model(str(weights_path), device=self.device)
        logging.info('[gpu-whisper] loaded %s on %s (%s)', weights_path.name, self.device, torch.cuda.get_device_name(0))

    def transcribe(
        self,
        pcm,
        language=None,
        beam_size=1,
        temperature=0,
        max_new_tokens=128,
        condition_on_previous_text=False,
        initial_prompt=None,
        vad_filter=False,
        compression_ratio_threshold=None,
        log_prob_threshold=None,
    ):
        import numpy as np
        import torch

        audio = np.asarray(pcm, dtype=np.float32)
        options = {
            'fp16': True,
            'beam_size': max(1, min(int(beam_size or 1), 5)),
            'temperature': 0.0,
            'condition_on_previous_text': bool(condition_on_previous_text),
            'without_timestamps': True,
        }
        if language:
            options['language'] = language
        if initial_prompt:
            options['initial_prompt'] = initial_prompt

        with torch.inference_mode():
            result = self.model.transcribe(audio, **options)

        segments = []
        for seg in result.get('segments') or []:
            text = (seg.get('text') or '').strip()
            if not text:
                continue
            segments.append(
                Segment(
                    text=text,
                    start=float(seg.get('start', 0.0)),
                    end=float(seg.get('end', 0.0)),
                    avg_logprob=float(seg.get('avg_logprob', -0.2)),
                    no_speech_prob=float(seg.get('no_speech_prob', 0.01)),
                    compression_ratio=float(seg.get('compression_ratio', 1.0)),
                )
            )
        return segments, None


def try_load(models_root):
    model_dir = Path(models_root) / 'whisper-gpu'
    weights = model_dir / 'large-v3-turbo.pt'
    if not weights.is_file():
        return None
    try:
        import torch
        if not torch.cuda.is_available():
            return None
        return TorchGpuWhisperModel(weights)
    except Exception:
        logging.warning('[gpu-whisper] unavailable, falling back to CPU faster-whisper', exc_info=True)
        return None
