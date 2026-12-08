#!/usr/bin/env python3
"""Local English Step 1: isolated Cohere, or the original mlx-whisper flags.

Cloud ASR and accepted captions bypass this local-only entry entirely.
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", type=Path, help="input WAV")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    # Never accidentally turn an explicitly cloud-selected run into local ASR.
    engine = (os.environ.get("ASR_ENGINE", "").strip()
              or os.environ.get("SRT_ASR_ENGINE", "").strip() or "mlx").lower()
    if engine in {"runpod", "vast"}:
        parser.error("cloud ASR bypasses transcribe_en.py; use the existing cloud_asr.sh command")
    if not args.audio.is_file():
        parser.error("input audio does not exist")
    output_dir = args.output_dir or args.audio.parent
    output_dir.mkdir(parents=True, exist_ok=True)
    name = args.audio.stem + "_en"
    output = output_dir / (name + ".srt")
    python = os.environ.get("SRT_COHERE_PYTHON")
    model = os.environ.get("SRT_COHERE_MODEL")
    reason = "SRT_COHERE_PYTHON and SRT_COHERE_MODEL must both be set"
    if python and model:
        # Stage results: a failed backend must never publish partial subtitles.
        with tempfile.TemporaryDirectory(prefix=".cohere-en-", dir=output_dir) as temp:
            staged = Path(temp) / output.name
            try:
                result = subprocess.run([
                    python, str(Path(__file__).with_name("cohere_en.py")),
                    model, str(args.audio), str(staged),
                ], check=False)
                if result.returncode == 0 and staged.is_file() and staged.stat().st_size > 1:
                    staged.replace(output)
                    print(f"Cohere English transcript: {output}", flush=True)
                    return 0
                reason = f"Cohere failed or returned no SRT (exit {result.returncode})"
            except OSError as exc:
                reason = f"Cohere environment unavailable ({exc})"
    print(f"Falling back to mlx_whisper: {reason}", file=sys.stderr, flush=True)
    try:
        return subprocess.run([
            "mlx_whisper", str(args.audio),
            "--model", "mlx-community/whisper-large-v3-mlx", "--language", "en",
            "--condition-on-previous-text", "False", "--hallucination-silence-threshold", "2",
            "--output-format", "srt", "--output-dir", str(output_dir), "--output-name", name,
        ], check=False).returncode
    except OSError as exc:
        print(f"Cannot run mlx_whisper: {exc}; install mlx-whisper and add its executable "
              "directory to PATH (commonly $HOME/.local/bin).", file=sys.stderr)
        return 127


if __name__ == "__main__":
    sys.exit(main())
