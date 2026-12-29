"""Optional PyTorch CUDA Whisper backend for GPU hosts (e.g. DGX Spark GB10).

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
    def __init__(self, model_dir):
        import torch
        from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

        self.device = 'cuda'
        self.dtype = torch.float16
        self.processor = AutoProcessor.from_pretrained(str(model_dir), local_files_only=True)
        self.model = AutoModelForSpeechSeq2Seq.from_pretrained(
            str(model_dir),
            dtype=self.dtype,
            low_cpu_mem_usage=True,
            local_files_only=True,
        ).to(self.device)
        self.model.eval()
        logging.info('[gpu-whisper] loaded %s on %s (%s)', model_dir.name, self.device, torch.cuda.get_device_name(0))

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
        duration = round(len(audio) / 16000.0, 3) if len(audio) else 0.0
        inputs = self.processor(audio, sampling_rate=16000, return_tensors='pt')
        input_features = inputs.input_features.to(self.device, dtype=self.dtype)

        gen_kwargs = {
            'max_new_tokens': max(1, min(int(max_new_tokens or 128), 256)),
            'num_beams': max(1, min(int(beam_size or 1), 5)),
            'do_sample': False,
        }
        if language:
            gen_kwargs['language'] = language
            gen_kwargs['task'] = 'transcribe'

        with torch.inference_mode():
            predicted_ids = self.model.generate(input_features, **gen_kwargs)

        text = self.processor.batch_decode(predicted_ids, skip_special_tokens=True)[0].strip()
        if not text:
            return [], None
        return [Segment(text=text, start=0.0, end=duration)], None


def try_load(models_root):
    model_dir = Path(models_root) / 'whisper-gpu'
    if not (model_dir / 'config.json').is_file():
        return None
    try:
        import torch
        if not torch.cuda.is_available():
            return None
        return TorchGpuWhisperModel(model_dir)
    except Exception:
        logging.warning('[gpu-whisper] unavailable, falling back to CPU faster-whisper', exc_info=True)
        return None
