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

PROBE_SPEC = importlib.util.spec_from_file_location(
    "cc_probe_for_contract", Path(__file__).parents[1] / "scripts" / "cc_probe.py"
)
probe = importlib.util.module_from_spec(PROBE_SPEC)
PROBE_SPEC.loader.exec_module(probe)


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
        index = int(output_name.split("_")[1]) - 1
        text = asr_texts[index]
        return {
            "text": text,
            "language": (lang or "en").split("-", 1)[0],
            "segments": [
                {"start": 0, "end": 25, "text": text, "no_speech_prob": 0.01, "avg_logprob": -0.1}
            ],
        }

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
    condensed = ["alpha bravo charlie delta", "india juliet kilo lima", "quebec romeo sierra tango"]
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


@pytest.mark.parametrize(
    ("asr", "cc_text"),
    [
        ("成功跟失败两个要件因为学习复杂获得大脑", "成功跟失敗兩個要件因為學習複雜獲得大腦"),
        ("成功跟失敗兩個要件因為學習複雜獲得大腦", "成功跟失败两个要件因为学习复杂获得大脑"),
    ],
)
def test_simplified_and_traditional_are_canonicalized_both_directions(asr, cc_text):
    assert cc.ngram_overlap(asr, cc_text)[0] == 1


def test_latin_uses_word_bigrams_and_casefold():
    overlap, mode = cc.ngram_overlap("HELLO Friendly Wide World", "hello friendly wide world")
    assert (overlap, mode) == (1, "latin_word_2gram")


def test_directional_containment_counts_asr_grams_against_cc_set():
    overlap, _ = cc.ngram_overlap("one two three four five", "zero one two three four five six seven")
    assert overlap == 1


def test_single_bigram_is_not_sufficient_evidence():
    with pytest.raises(ValueError, match="insufficient_distinct_ngrams"):
        cc.ngram_overlap("Thank you", "Thank you")


def test_short_audio_windows_overlap_but_never_exceed_duration():
    assert cc.calculate_windows(20, 3, 25) == [(0.0, 20), (0.0, 20), (0.0, 20)]
    assert cc.calculate_windows(100, 1, 25) == [(37.5, 62.5)]
    spans = cc.calculate_windows(40, 3, 25)
    assert spans[0][0] > 0 and spans[-1][1] < 40
    assert all(0 <= start < end <= 40 for start, end in spans)
    assert spans[0][1] > spans[1][0]


def test_missing_cc_cue_in_region_is_exit_2_without_asr(monkeypatch, capsys, tmp_path):
    one_cue = "1\n00:00:00,000 --> 00:00:05,000\nhello world\n"
    called = False

    def forbidden(*_args):
        nonlocal called
        called = True

    code, envelope, roots = run_main(
        monkeypatch, capsys, tmp_path, WINDOW_TEXTS, srt_text=one_cue, asr_runner=forbidden
    )
    assert (code, envelope["decision"], envelope["reason"]) == (2, "fallback_asr", "window_1_no_cue_rich_window")
    assert called is False
    assert roots == []


def test_empty_text_cue_matches_probe_contract_and_is_exit_2(monkeypatch, capsys, tmp_path):
    empty_cue = "\ufeff1\r\n00:00:00,000 --> 00:00:05,000\r\n"
    for parser in (probe.parse_srt, cc.parse_srt):
        with pytest.raises(ValueError, match="malformed_srt_block"):
            parser(empty_cue)
    code, envelope, roots = run_main(
        monkeypatch, capsys, tmp_path, WINDOW_TEXTS, srt_text=empty_cue
    )
    assert (code, envelope["decision"]) == (2, "fallback_asr")
    assert envelope["reason"].startswith("invalid_srt:")
    assert roots == []


def test_parser_accepts_bom_crlf_fraction_variants_and_trailing_blank_blocks():
    text = (
        "\ufeff1\r\n00:00:01.2 --> 00:00:02,34\r\nfirst\r\nline\r\n\r\n"
        "2\r\n00:00:03,004 --> 00:00:04.005\r\nsecond\r\n\r\n\r\n"
    )
    expected = [
        {"start": 1.2, "end": 2.34, "text": "first line"},
        {"start": 3.004, "end": 4.005, "text": "second"},
    ]
    assert probe.parse_srt(text) == cc.parse_srt(text) == expected


def test_envelope_fields_and_temp_cleanup(monkeypatch, capsys, tmp_path):
    code, envelope, roots = run_main(monkeypatch, capsys, tmp_path, WINDOW_TEXTS, lang="en")
    assert code == 0
    assert set(envelope) == {"decision", "reason", "exit_code", "windows", "min_overlap", "normalization"}
    assert envelope["normalization"] == "opencc_s2twp+unicode_casefold"
    assert envelope["min_overlap"] == 0.5
    assert len(envelope["windows"]) == 3
    assert all({"start_sec", "end_sec", "overlap", "passed", "attempts", "evidence", "asr_chars", "cc_chars"} <= set(window) for window in envelope["windows"])
    assert roots and all(not root.exists() for root in roots)


@pytest.mark.parametrize(
    ("lang", "expected"),
    [(None, []), ("en", ["--language", "en"]), ("zh-TW", ["--language", "zh"])],
)
def test_run_asr_only_passes_language_when_provided(monkeypatch, tmp_path, lang, expected):
    commands = []

    def fake_run(command):
        commands.append(command)
        (tmp_path / "sample.json").write_text(json.dumps({"text": "spoken words", "segments": []}), encoding="utf-8")

    monkeypatch.setattr(cc, "_run", fake_run)
    assert cc.run_asr(tmp_path / "sample.wav", tmp_path, "sample", lang)["text"] == "spoken words"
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


def test_silence_hallucination_is_not_valid_evidence(monkeypatch, capsys, tmp_path):
    def silent_asr(_clip, _directory, _output_name, _lang):
        return {
            "text": "Thank you.",
            "segments": [
                {"start": 0, "end": 25, "text": "Thank you.", "no_speech_prob": 0.98, "avg_logprob": -0.1}
            ],
        }

    code, envelope, _ = run_main(
        monkeypatch, capsys, tmp_path, WINDOW_TEXTS, asr_runner=silent_asr
    )
    assert code == 2
    assert envelope["windows"][0]["overlap"] is None
    # Rejected by the speech-probability gate, not by n-gram count: high
    # no_speech_prob must disqualify the segment even when logprob is confident.
    assert envelope["windows"][0]["evidence"].startswith("voiced_audio_too_short")


def test_confident_silence_hallucination_with_measured_values_is_rejected(monkeypatch, capsys, tmp_path):
    """Real measurement: 25s of digital silence transcribed by whisper-large-v3
    as a fluent 20-character Chinese sentence, no_speech_prob=0.7827 and
    avg_logprob=-0.0675. It carries far more than MIN_DISTINCT_NGRAMS trigrams
    and far more than MIN_VOICED_SEC seconds, so only the probability gate can
    stop it. Guards it against regressing to an OR condition."""
    hallucination = "请不吝点赞 订阅 转发 打赏支持明镜与点点栏目"

    def confident_silence(_clip, _directory, _output_name, _lang):
        return {
            "text": hallucination,
            "segments": [
                {
                    "start": 0,
                    "end": 30,
                    "text": hallucination,
                    "no_speech_prob": 0.7827,
                    "avg_logprob": -0.0675,
                }
            ],
        }

    # Worst case: the CC at every window matches the hallucination, so overlap
    # would be 1.0 and the track accepted if the segment counted as evidence.
    # The CC must go through srt_text -- asr_texts is ignored once asr_runner is set.
    code, envelope, _ = run_main(
        monkeypatch,
        capsys,
        tmp_path,
        [hallucination] * 3,
        srt_text=srt_for_windows([hallucination] * 3),
        asr_runner=confident_silence,
    )
    assert code == 2
    assert envelope["windows"][0]["overlap"] is None
    assert envelope["windows"][0]["evidence"].startswith("voiced_audio_too_short")


def test_insufficient_speech_retries_a_cue_rich_window_in_same_region(monkeypatch, capsys, tmp_path):
    texts = [
        "alpha bravo charlie delta echo foxtrot golf hotel",
        "second head window carries enough different spoken words",
        "india juliet kilo lima mike november oscar papa",
        "second middle window carries enough different spoken words",
        "second tail window carries enough different spoken words",
        "quebec romeo sierra tango uniform victor whiskey xray",
    ]
    spans = [(15, 40), (60, 85), (137.5, 162.5), (180, 205), (215, 240), (260, 285)]
    srt_text = "\n\n".join(
        f"{index}\n{timestamp(start)} --> {timestamp(end)}\n{text}"
        for index, ((start, end), text) in enumerate(zip(spans, texts), 1)
    ) + "\n"

    def retry_asr(_clip, _directory, output_name, _lang):
        region, attempt = map(int, output_name.split("_")[1:])
        if region == 1 and attempt == 1:
            text, probability = "Thank you.", 0.98
        else:
            text = {1: texts[1], 2: texts[2], 3: texts[5]}[region]
            probability = 0.01
        return {
            "text": text,
            "segments": [
                {"start": 0, "end": 25, "text": text, "no_speech_prob": probability, "avg_logprob": -0.1}
            ],
        }

    code, envelope, _ = run_main(
        monkeypatch, capsys, tmp_path, WINDOW_TEXTS, srt_text=srt_text, asr_runner=retry_asr
    )
    assert code == 0
    assert envelope["windows"][0]["attempts"] == 2
    assert envelope["windows"][0]["start_sec"] == 60


def test_unsupported_script_is_explicit_fallback(monkeypatch, capsys, tmp_path):
    russian = srt_for_windows(["привет мир снова сегодня", "привет мир снова завтра", "привет мир снова вечером"])
    code, envelope, roots = run_main(monkeypatch, capsys, tmp_path, WINDOW_TEXTS, srt_text=russian, lang="ru")
    assert (code, envelope["decision"], envelope["reason"]) == (
        2, "fallback_asr", "unsupported_cc_script:only_cjk_latin_supported"
    )
    assert roots == []


def test_missing_opencc_is_explicit_environment_error(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(cc, "_OPENCC", None)
    chinese = srt_for_windows(["今天我們討論投資市場", "接下來分析公司財報", "最後回答觀眾問題"])
    code, envelope, _ = run_main(monkeypatch, capsys, tmp_path, WINDOW_TEXTS, srt_text=chinese)
    assert (code, envelope["decision"], envelope["reason"]) == (
        3, "error", "opencc_unavailable_for_chinese_normalization"
    )
