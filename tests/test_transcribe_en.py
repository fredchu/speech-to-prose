"""Exercise the real local entry and isolated helper with controlled backends."""
import json
import os
from pathlib import Path
import subprocess
import sys
import wave

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from cohere_en import sentence_cues


@pytest.fixture
def setup(tmp_path):
    audio = tmp_path / "a recording.wav"
    with wave.open(str(audio), "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        stream.writeframes(b"\0\0" * 48000)
    model = tmp_path / "model"
    model.mkdir()
    (model / "config.json").write_text("{}")
    (model / "model.safetensors").touch()
    package = tmp_path / "mlx_audio"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "stt.py").write_text('''
import json, os
from types import SimpleNamespace
class Model:
    def generate(self, audio, **kwargs):
        with open(os.environ["CALL_LOG"], "w") as f:
            json.dump({"audio": audio, **kwargs}, f)
        if os.environ.get("EMPTY_RESULT"):
            return SimpleNamespace(text="", segments=[])
        if os.environ.get("BROKEN_RESULT"):
            raise RuntimeError("broken backend")
        return SimpleNamespace(text=("Missing text" if os.environ.get("MISMATCH_RESULT")
                                     else "Hello, world. Again!"), segments=[{
            "start": 0, "end": 3, "text": "Hello, world. Again!",
            "words": [{"text": "Hello,", "start": 0, "end": 0.5},
                      {"text": "world.", "start": 0.5, "end": 1},
                      {"text": "Again!", "start": 1.2, "end": 2}]}])
def load(model):
    return Model()
''')
    whisper = tmp_path / "mlx_whisper"
    whisper.write_text(f'''#!{sys.executable}
import json, os, pathlib, sys
args = sys.argv[1:]
pathlib.Path(os.environ["WHISPER_LOG"]).write_text(json.dumps(args))
out = pathlib.Path(args[args.index("--output-dir")+1]) / (args[args.index("--output-name")+1]+".srt")
out.write_text("1\\n00:00:00,000 --> 00:00:01,000\\nWhisper output.\\n")
''')
    whisper.chmod(0o755)
    env = dict(os.environ, PATH=str(tmp_path) + os.pathsep + os.environ["PATH"],
               PYTHONPATH=str(tmp_path), CALL_LOG=str(tmp_path / "cohere.json"),
               WHISPER_LOG=str(tmp_path / "whisper.json"))
    for key in ("SRT_COHERE_PYTHON", "SRT_COHERE_MODEL", "ASR_ENGINE", "SRT_ASR_ENGINE"):
        env.pop(key, None)
    return tmp_path, audio, model, env


def run(setup):
    tmp, audio, _, env = setup
    return subprocess.run([sys.executable, str(ROOT / "scripts/transcribe_en.py"),
                           str(audio), "--output-dir", str(tmp / "out")],
                          env=env, capture_output=True, text=True)


def assert_whisper(setup, result):
    tmp, audio, _, _ = setup
    assert result.returncode == 0, result.stderr
    args = json.loads((tmp / "whisper.json").read_text())
    assert args == [str(audio), "--model", "mlx-community/whisper-large-v3-mlx",
                    "--language", "en", "--condition-on-previous-text", "False",
                    "--hallucination-silence-threshold", "2", "--output-format", "srt",
                    "--output-dir", str(tmp / "out"), "--output-name", "a recording_en"]
    assert len([line for line in result.stderr.splitlines() if line.startswith("Falling back")]) == 1
    assert (tmp / "out/a recording_en.srt").is_file()


def test_configured_cohere_real_helper(setup):
    tmp, _, model, env = setup
    env.update(SRT_COHERE_PYTHON=sys.executable, SRT_COHERE_MODEL=str(model))
    result = run(setup)
    assert result.returncode == 0, result.stderr
    assert json.loads((tmp / "cohere.json").read_text()) == {
        "audio": str(setup[1]), "language": "en", "transcript_mode": "verbatim", "word_timestamps": True}
    assert not (tmp / "whisper.json").exists()
    srt = (tmp / "out/a recording_en.srt").read_text()
    assert "Hello," in srt and "Again!" in srt
    # Check emitted cue timing, not just mocked routing or documentation.
    import re
    times = re.findall(r"(\d\d:\d\d:\d\d,\d{3}) --> (\d\d:\d\d:\d\d,\d{3})", srt)
    assert times and all(a < b for a, b in times)
    assert all(a[1] <= b[0] for a, b in zip(times, times[1:]))


@pytest.mark.parametrize("configuration", ["unset", "only_python", "only_model", "bad_python", "bad_model", "empty", "broken", "mismatch"])
def test_whisper_fallback(setup, configuration):
    tmp, _, model, env = setup
    if configuration not in {"unset", "only_model"}:
        env["SRT_COHERE_PYTHON"] = sys.executable
    if configuration not in {"unset", "only_python"}:
        env["SRT_COHERE_MODEL"] = str(model)
    if configuration == "bad_python":
        env["SRT_COHERE_PYTHON"] = str(tmp / "missing-python")
    if configuration == "bad_model":
        env["SRT_COHERE_MODEL"] = str(tmp / "missing-model")
    if configuration == "empty":
        env["EMPTY_RESULT"] = "1"
    if configuration == "broken":
        env["BROKEN_RESULT"] = "1"
    if configuration == "mismatch":
        env["MISMATCH_RESULT"] = "1"
    assert_whisper(setup, run(setup))
    assert not list((tmp / "out").glob(".cohere-en-*"))


@pytest.mark.parametrize("variable", ["ASR_ENGINE", "SRT_ASR_ENGINE"])
@pytest.mark.parametrize("engine", ["runpod", "vast"])
def test_cloud_cannot_enter_local_asr(setup, variable, engine):
    tmp, _, model, env = setup
    env.update(SRT_COHERE_PYTHON=sys.executable, SRT_COHERE_MODEL=str(model))
    env[variable] = engine
    result = run(setup)
    assert result.returncode == 2
    assert "cloud ASR bypasses" in result.stderr
    assert not (tmp / "cohere.json").exists()
    assert not (tmp / "whisper.json").exists()


def test_grouping_preserves_unaligned_words_and_clamps_overlap():
    segments = [{"start": 0, "end": 2, "text": "Hello missing, world.", "words": [
        {"text": "hello", "start": 0, "end": 1},
        {"text": "world", "start": 0.9, "end": 2}]}]
    cues = sentence_cues(segments, 2)
    assert "".join(c[2] for c in cues) == segments[0]["text"]
    assert all(0 <= a < b <= 2000 for a, b, _ in cues)
    assert all(a[1] <= b[0] for a, b in zip(cues, cues[1:]))


def test_impossible_timestamps_raise_instead_of_dropping_text():
    with pytest.raises(ValueError):
        sentence_cues([{"start": 0, "end": 20, "text": "No alignment.", "words": []}], 20)
    with pytest.raises(ValueError):
        sentence_cues([{"start": 0, "end": 2, "text": "Bad", "words": [
            {"text": "Bad", "start": 10, "end": 11}]}], 2)
