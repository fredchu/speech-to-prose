from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest


SPEC = importlib.util.spec_from_file_location(
    "cc_verify_windows", Path(__file__).parents[1] / "scripts" / "cc_verify_windows.py"
)
cc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cc)


WINDOW_TEXTS = [
    "alpha bravo charlie delta echo foxtrot golf hotel",
    "india juliet kilo lima mike november oscar papa",
    "quebec romeo sierra tango uniform victor whiskey xray",
]


def timestamp(seconds):
    hours, remainder = divmod(int(seconds), 3600)
    minutes, secs = divmod(remainder, 60)
    millis = round((seconds - int(seconds)) * 1000)
    return f"{hours:02}:{minutes:02}:{secs:02},{millis:03}"


def srt_for_windows(texts=WINDOW_TEXTS, duration=300):
    spans = cc.calculate_windows(duration)
    return "\n\n".join(
        f"{index}\n{timestamp(start)} --> {timestamp(end)}\n{text}"
        for index, ((start, end), text) in enumerate(zip(spans, texts), 1)
    ) + "\n"


def run_main(monkeypatch, capsys, tmp_path, asr_texts, *, srt_text=None, duration=300, lang=None, asr_runner=None):
    srt_path, audio_path = tmp_path / "cc.srt", tmp_path / "audio.m4a"
    srt_path.write_text(srt_text or srt_for_windows(duration=duration), encoding="utf-8")
    audio_path.write_bytes(b"audio")
    temp_roots = []
    real_mkdtemp = cc.tempfile.mkdtemp

    def fake_mkdtemp(**kwargs):
        path = real_mkdtemp(dir=tmp_path, **kwargs)
        temp_roots.append(Path(path))
        return path

    def fake_cut(_audio, output, _start, _end):
        output.write_bytes(b"window")

    def fake_asr(_clip, _directory, output_name, actual_lang):
        assert actual_lang == lang
        return asr_texts[int(output_name.rsplit("_", 1)[1]) - 1]

    monkeypatch.setattr(cc.tempfile, "mkdtemp", fake_mkdtemp)
    monkeypatch.setattr(cc, "cut_audio_window", fake_cut)
    monkeypatch.setattr(cc, "run_asr", asr_runner or fake_asr)
    argv = ["--srt", str(srt_path), "--audio", str(audio_path), "--duration", str(duration)]
    if lang:
        argv += ["--lang", lang]
    code = cc.main(argv)
    captured = capsys.readouterr()
    assert captured.err == ""
    envelope = json.loads(captured.out)
    assert envelope["exit_code"] == code
    return code, envelope, temp_roots


def test_three_high_overlap_windows_pass(monkeypatch, capsys, tmp_path):
    code, envelope, _ = run_main(monkeypatch, capsys, tmp_path, WINDOW_TEXTS)
    assert (code, envelope["decision"], envelope["reason"]) == (0, "use_cc", "verified")
    assert all(window["passed"] and window["overlap"] == 1 for window in envelope["windows"])


def test_translation_track_is_rejected(monkeypatch, capsys, tmp_path):
    chinese = ["今天我們討論投資市場", "接下來分析公司財報", "最後回答觀眾問題"]
    code, envelope, _ = run_main(monkeypatch, capsys, tmp_path, WINDOW_TEXTS, srt_text=srt_for_windows(chinese))
    assert code == 2
    assert all(window["overlap"] == 0 for window in envelope["windows"])


def test_condensed_track_has_low_directional_containment(monkeypatch, capsys, tmp_path):
    condensed = ["alpha bravo charlie", "india juliet kilo", "quebec romeo sierra"]
    code, envelope, _ = run_main(monkeypatch, capsys, tmp_path, WINDOW_TEXTS, srt_text=srt_for_windows(condensed))
    assert code == 2
    assert max(window["overlap"] for window in envelope["windows"]) < 0.5


def test_offset_track_is_rejected(monkeypatch, capsys, tmp_path):
    shifted_asr = WINDOW_TEXTS[1:] + WINDOW_TEXTS[:1]
    code, envelope, _ = run_main(monkeypatch, capsys, tmp_path, shifted_asr)
    assert code == 2
    assert all(window["overlap"] == 0 for window in envelope["windows"])


def test_one_failed_window_rejects_all(monkeypatch, capsys, tmp_path):
    asr = [WINDOW_TEXTS[0], "completely unrelated spoken content here", WINDOW_TEXTS[2]]
    code, envelope, roots = run_main(monkeypatch, capsys, tmp_path, asr)
    assert code == 2
    assert [window["passed"] for window in envelope["windows"]] == [True, False, True]
    assert envelope["reason"].startswith("window_2_overlap_below_minimum:0.0<")
    assert all(not root.exists() for root in roots)


def test_cjk_uses_character_trigrams():
    overlap, mode = cc.ngram_overlap("今天天氣真的很好", "今天天氣真的很好")
    assert (overlap, mode) == (1, "cjk_char_3gram")


def test_latin_uses_word_bigrams_and_casefold():
    overlap, mode = cc.ngram_overlap("HELLO Friendly World", "hello friendly world")
    assert (overlap, mode) == (1, "latin_word_2gram")


def test_directional_containment_counts_asr_grams_against_cc_set():
    overlap, _ = cc.ngram_overlap("one two three four five", "zero one two three four five six seven")
    assert overlap == 1


def test_short_audio_windows_overlap_but_never_exceed_duration():
    assert cc.calculate_windows(20, 3, 25) == [(0.0, 20), (0.0, 20), (0.0, 20)]
    assert cc.calculate_windows(100, 1, 25) == [(37.5, 62.5)]
    spans = cc.calculate_windows(40, 3, 25)
    assert spans[0][0] > 0 and spans[-1][1] < 40
    assert all(0 <= start < end <= 40 for start, end in spans)
    assert spans[0][1] > spans[1][0]


def test_missing_cc_cue_in_window_is_exit_3_without_asr(monkeypatch, capsys, tmp_path):
    one_cue = "1\n00:00:00,000 --> 00:00:05,000\nhello world\n"
    called = False

    def forbidden(*_args):
        nonlocal called
        called = True

    code, envelope, roots = run_main(
        monkeypatch, capsys, tmp_path, WINDOW_TEXTS, srt_text=one_cue, asr_runner=forbidden
    )
    assert (code, envelope["decision"], envelope["reason"]) == (3, "error", "window_1_has_no_cc_cue")
    assert called is False
    assert roots == []


def test_envelope_fields_and_temp_cleanup(monkeypatch, capsys, tmp_path):
    code, envelope, roots = run_main(monkeypatch, capsys, tmp_path, WINDOW_TEXTS, lang="en")
    assert code == 0
    assert set(envelope) == {"decision", "reason", "exit_code", "windows", "min_overlap"}
    assert envelope["min_overlap"] == 0.5
    assert len(envelope["windows"]) == 3
    assert all(set(window) == {"start_sec", "end_sec", "overlap", "passed", "asr_chars", "cc_chars"} for window in envelope["windows"])
    assert roots and all(not root.exists() for root in roots)


@pytest.mark.parametrize(
    ("lang", "expected"),
    [(None, []), ("en", ["--language", "en"]), ("zh-TW", ["--language", "zh"])],
)
def test_run_asr_only_passes_language_when_provided(monkeypatch, tmp_path, lang, expected):
    commands = []

    def fake_run(command):
        commands.append(command)
        (tmp_path / "sample.txt").write_text("spoken words", encoding="utf-8")

    monkeypatch.setattr(cc, "_run", fake_run)
    assert cc.run_asr(tmp_path / "sample.wav", tmp_path, "sample", lang) == "spoken words"
    command = commands[0]
    assert command[:2] == ["mlx_whisper", str(tmp_path / "sample.wav")]
    if expected:
        assert command[-2:] == expected
    else:
        assert "--language" not in command


def test_cut_audio_uses_precise_post_input_seek(monkeypatch, tmp_path):
    commands = []
    output = tmp_path / "window.wav"

    def fake_run(command):
        commands.append(command)
        output.write_bytes(b"wav")

    monkeypatch.setattr(cc, "_run", fake_run)
    cc.cut_audio_window(tmp_path / "full.m4a", output, 12.25, 37.25)
    command = commands[0]
    assert command.index("-ss") > command.index("-i")
    assert command[command.index("-ss") + 1] == "12.250000"
    assert command[command.index("-t") + 1] == "25.000000"
