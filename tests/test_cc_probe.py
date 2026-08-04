from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest


SPEC = importlib.util.spec_from_file_location("cc_probe", Path(__file__).parents[1] / "scripts" / "cc_probe.py")
cc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cc)

TEXT_SPEC = importlib.util.spec_from_file_location(
    "srt_to_text", Path(__file__).parents[1] / "scripts" / "srt_to_text.py"
)
srt_to_text = importlib.util.module_from_spec(TEXT_SPEC)
TEXT_SPEC.loader.exec_module(srt_to_text)

TIMESTAMP_SPEC = importlib.util.spec_from_file_location(
    "prose_timestamp", Path(__file__).parents[1] / "scripts" / "prose_timestamp.py"
)
prose_timestamp = importlib.util.module_from_spec(TIMESTAMP_SPEC)
TIMESTAMP_SPEC.loader.exec_module(prose_timestamp)


FORMATS = [
    {"ext": ext, "name": "Chinese (Taiwan)"}
    for ext in ("json3", "srv1", "srv2", "srv3", "ttml", "srt", "vtt")
]


def records(name="English", exts=("srt", "vtt")):
    return [{"ext": ext, "name": name} for ext in exts]


def healthy_cues(duration=120):
    return [
        {"start": float(start), "end": float(start + 4), "text": f"cue {index}"}
        for index, start in enumerate(range(0, duration, 8), 1)
    ]


def srt_for(cues):
    def timestamp(seconds):
        millis = round((seconds - int(seconds)) * 1000)
        hours, remainder = divmod(int(seconds), 3600)
        minutes, secs = divmod(remainder, 60)
        return f"{hours:02}:{minutes:02}:{secs:02},{millis:03}"

    return "\n\n".join(
        f"{index}\n{timestamp(cue['start'])} --> {timestamp(cue['end'])}\n{cue['text']}"
        for index, cue in enumerate(cues, 1)
    ) + "\n"


def test_ep219_shape_selects_exact_zh_tw_srt():
    choice = cc.select_track({"zh-TW": FORMATS}, "zh-TW")
    assert (choice["language_key"], choice["ext"], choice["reason"]) == ("zh-TW", "srt", None)


def test_ted_translation_trap_selects_spoken_english():
    subtitles = {"en": records(), "zh-TW": records("Chinese (Taiwan)"), "zh-CN": records("Chinese (Simplified)")}
    choice = cc.select_track(subtitles, "en")
    assert choice["language_key"] == "en"
    assert {item["language_key"] for item in choice["eliminated"]} == {"zh-TW", "zh-CN"}


def test_only_foreign_tracks_are_rejected():
    choice = cc.select_track({"zh-TW": FORMATS}, "en")
    assert choice["reason"] == "no_matching_language"


def test_same_family_tie_is_ambiguous():
    subtitles = {"zh-TW": records("Traditional"), "zh-Hant": records("Traditional")}
    metrics = {key: {"cue_count": 20, "time_span": 100} for key in subtitles}
    assert cc.select_track(subtitles, "zh-HK", metrics)["reason"] == "ambiguous_track_choice"


@pytest.mark.parametrize(
    "bucket",
    [
        [{"ext": "srt", "name": "A"}, {"ext": "srt", "name": "A"}],
        [{"ext": "srt", "name": "A"}, {"ext": "vtt", "name": "B"}],
    ],
)
def test_duplicate_ext_or_different_name_is_ambiguous(bucket):
    assert cc.select_track({"en": bucket}, "en")["reason"] == "ambiguous_track_choice"


def test_exact_match_beats_family_fallback():
    choice = cc.select_track({"zh": records(), "zh-TW": FORMATS}, "zh-TW")
    assert choice["language_key"] == "zh-TW"


def test_family_fallback_prefers_more_cues_then_span():
    subtitles = {"en-US": records(), "en-GB": records()}
    metrics = {"en-US": {"cue_count": 20, "time_span": 80}, "en-GB": {"cue_count": 21, "time_span": 70}}
    assert cc.select_track(subtitles, "en-AU", metrics)["language_key"] == "en-GB"


def test_family_fallback_uses_span_after_cue_count():
    subtitles = {"en-US": records(), "en-GB": records()}
    metrics = {"en-US": {"cue_count": 20, "time_span": 80}, "en-GB": {"cue_count": 20, "time_span": 90}}
    assert cc.select_track(subtitles, "en-AU", metrics)["language_key"] == "en-GB"


def test_parse_srt_multiline_and_track_metrics():
    cues = cc.parse_srt("1\n00:00:01,250 --> 00:00:03,000\nhello\nworld\n\n2\n00:00:05.000 --> 00:00:08.500\nbye\n")
    assert cues[0] == {"start": 1.25, "end": 3.0, "text": "hello world"}
    assert cc.track_metrics(cues) == {"cue_count": 2, "time_span": 7.25}


def test_parse_srt_allows_arrow_in_cue_text():
    cues = cc.parse_srt("1\n00:00:01,000 --> 00:00:03,000\nsource --> destination\n")
    assert cues[0]["text"] == "source --> destination"


def test_empty_text_cue_is_structurally_invalid():
    with pytest.raises(ValueError, match="malformed_srt_block"):
        cc.parse_srt("1\r\n00:00:01,000 --> 00:00:03,000\r\n")


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (lambda cues: cues[:10], "tail_coverage_failed"),
        (lambda cues: [{**cue, "start": cue["start"] + 20, "end": cue["end"] + 20} for cue in cues], "head_coverage_failed"),
        (lambda cues: cues[:5] + [{**cue, "start": cue["start"] + 40, "end": cue["end"] + 40} for cue in cues[5:]], "max_internal_gap_failed"),
        (lambda cues: [cues[index] for index in (0, 3, 7, 11, 14)], "cue_density_failed"),
        (lambda cues: cues[:5] + [cues[3]] + cues[6:], "timeline_invalid"),
    ],
)
def test_each_guard_rejects_its_failure(mutate, reason):
    _, actual = cc.evaluate_guards(mutate(healthy_cues()), 120)
    assert actual == reason


def test_healthy_guards_pass_with_actual_values():
    guards, reason = cc.evaluate_guards(healthy_cues(), 120)
    assert reason is None
    assert guards["tail_coverage"]["passed"] is True
    assert guards["cues_per_min"]["value"] == 7.5
    assert guards["chars_per_min"] == {"value": 33.0, "minimum": 30.0, "passed": True}


@pytest.mark.parametrize("text", ["", "x", " \t\n"])
def test_char_density_rejects_near_empty_forced_track(text):
    cues = [{**cue, "text": text} for cue in healthy_cues()]
    guards, reason = cc.evaluate_guards(cues, 120)
    assert reason == "char_density_failed"
    assert guards["chars_per_min"]["passed"] is False


def test_contained_overlap_under_ratio_limit_passes():
    cues = healthy_cues()
    cues[0] = {**cues[0], "end": 12.0}
    cues[1] = {**cues[1], "end": 10.0}
    guards, reason = cc.evaluate_guards(cues, 120)
    assert reason is None
    assert guards["timeline"]["monotonic"] is True
    assert guards["timeline"]["overlap_ratio"] == pytest.approx(1 / 14, abs=1e-6)


def test_excessive_overlap_fails_timeline_guard():
    cues = [{**cue, "end": cue["start"] + 10} for cue in healthy_cues()]
    guards, reason = cc.evaluate_guards(cues, 120)
    assert reason == "timeline_invalid"
    assert guards["timeline"]["overlap_ratio"] == 1.0


def test_temporal_view_exposes_gap_hidden_by_file_order():
    cues = [{"start": 980.0, "end": 984.0, "text": "isolated late cue"}] + [
        {"start": float(start), "end": float(start + 4), "text": f"covered cue {start}"}
        for start in range(0, 601, 8)
    ]
    guards, reason = cc.evaluate_guards(cues, 1000)
    assert reason == "max_internal_gap_failed"
    assert guards["max_internal_gap_sec"]["value"] == 376.0


def test_one_out_of_order_cue_in_healthy_track_still_passes():
    cues = [
        {"start": float(start), "end": float(start + 1), "text": f"healthy cue {index}"}
        for index, start in enumerate(range(0, 540, 2), 1)
    ]
    cues.append(cues.pop(156))
    guards, reason = cc.evaluate_guards(cues, 540)
    assert reason is None
    assert guards["timeline"]["non_monotonic_ratio"] == pytest.approx(1 / 269, abs=1e-6)


@pytest.mark.parametrize(("cue_count", "passes"), [(51, True), (50, False)])
def test_non_monotonic_ratio_boundary(cue_count, passes):
    cues = [
        {"start": float(start), "end": float(start + 1), "text": f"boundary cue {index}"}
        for index, start in enumerate(range(0, cue_count * 2, 2), 1)
    ]
    cues.append(cues.pop(cue_count // 2))
    guards, reason = cc.evaluate_guards(cues, cue_count * 2)
    assert guards["timeline"]["non_monotonic_ratio"] == pytest.approx(1 / (cue_count - 1), abs=1e-6)
    assert (reason is None) is passes


def test_raw_preserving_stable_start_normalization():
    source = (
        "1\n00:00:02.000 --> 00:00:03.000  X-TIMESTAMP-MAP=keep\nlate first line\nlate second line\n\n"
        "2\n  00:00:01,000 --> 00:00:01,500\nearly\n\n"
        "3\n00:00:02,000 --> 00:00:02,500\nsame-start second\n"
    )
    normalized, report = cc.normalize_srt(source)
    assert report == {
        "applied": True,
        "strategy": "stable_start_v1",
        "input_cue_count": 3,
        "moved_position_count": 2,
    }
    assert normalized == (
        "1\n  00:00:01,000 --> 00:00:01,500\nearly\n\n"
        "2\n00:00:02.000 --> 00:00:03.000  X-TIMESTAMP-MAP=keep\nlate first line\nlate second line\n\n"
        "3\n00:00:02,000 --> 00:00:02,500\nsame-start second\n"
    )
    assert cc.normalize_srt(normalized) == (
        normalized,
        {"applied": False, "strategy": "stable_start_v1", "input_cue_count": 3, "moved_position_count": 0},
    )


def test_ordered_normalization_is_not_applied():
    source = srt_for(healthy_cues()[:3])
    assert cc.normalize_srt(source) == (
        source,
        {"applied": False, "strategy": "stable_start_v1", "input_cue_count": 3, "moved_position_count": 0},
    )


def test_normalized_output_keeps_downstream_consumers_in_time_order(tmp_path):
    source = srt_for(
        [
            {"start": 8.0, "end": 9.0, "text": "third words remain here"},
            {"start": 0.0, "end": 1.0, "text": "first words begin here"},
            {"start": 4.0, "end": 5.0, "text": "second words follow here"},
        ]
    )
    normalized, _ = cc.normalize_srt(source)
    path = tmp_path / "normalized.srt"
    path.write_text(normalized, encoding="utf-8")
    assert srt_to_text.srt_to_text(normalized).splitlines() == [
        "first words begin here",
        "second words follow here",
        "third words remain here",
    ]
    assert [start for start, _text in prose_timestamp.parse_srt(path)] == [0.0, 4.0, 8.0]


def run_main(monkeypatch, capsys, tmp_path, metadata, *, spoken_lang=None, downloader=None):
    monkeypatch.setattr(cc, "fetch_metadata", lambda _url: metadata)
    if downloader:
        monkeypatch.setattr(cc, "download_subtitle", downloader)
    argv = ["url", "--out-dir", str(tmp_path)]
    if spoken_lang:
        argv += ["--spoken-lang", spoken_lang]
    code = cc.main(argv)
    output = capsys.readouterr()
    assert output.err == ""
    envelope = json.loads(output.out)
    assert set(envelope) == {
        "decision",
        "reason",
        "exit_code",
        "lang",
        "track_choice",
        "guards",
        "srt_path",
        "window_verification",
        "normalization",
    }
    assert envelope["exit_code"] == code
    return code, envelope


def test_cli_parser_accepts_every_specified_flag(tmp_path):
    args = cc.build_parser().parse_args(
        [
            "url",
            "--out-dir",
            str(tmp_path),
            "--spoken-lang",
            "zh-TW",
            "--min-tail-coverage",
            "0.86",
            "--max-head-start-ratio",
            "0.04",
            "--max-gap-sec",
            "29",
            "--min-cues-per-min",
            "4",
            "--min-chars-per-min",
            "31",
            "--max-overlap-ratio",
            "0.09",
        ]
    )
    assert (
        args.spoken_lang,
        args.min_tail_coverage,
        args.max_head_start_ratio,
        args.max_gap_sec,
        args.min_cues_per_min,
        args.min_chars_per_min,
        args.max_overlap_ratio,
    ) == ("zh-TW", 0.86, 0.04, 29.0, 4.0, 31.0, 0.09)


def test_unknown_spoken_language_is_exit_2(monkeypatch, capsys, tmp_path):
    code, envelope = run_main(
        monkeypatch,
        capsys,
        tmp_path,
        {"extractor_key": "Youtube", "language": None, "subtitles": {"zh-TW": FORMATS}, "duration": 120},
    )
    assert (code, envelope["reason"], envelope["exit_code"]) == (2, "spoken_language_unknown", 2)


def test_empty_subtitles_is_exit_1(monkeypatch, capsys, tmp_path):
    code, envelope = run_main(monkeypatch, capsys, tmp_path, {"extractor_key": "Youtube", "subtitles": {}})
    assert (code, envelope["reason"]) == (1, "no_candidate_tracks")


def test_unsupported_extractor_is_exit_2(monkeypatch, capsys, tmp_path):
    code, envelope = run_main(monkeypatch, capsys, tmp_path, {"extractor_key": "Vimeo", "subtitles": {"en": records()}})
    assert (code, envelope["reason"]) == (2, "extractor_not_supported")


@pytest.mark.parametrize(
    "metadata",
    [
        {"extractor_key": "Youtube", "subtitles": []},
        {"extractor_key": "Youtube"},
        {"subtitles": {}},
        ["not", "metadata"],
    ],
)
def test_damaged_metadata_shape_is_exit_3(monkeypatch, capsys, tmp_path, metadata):
    code, envelope = run_main(monkeypatch, capsys, tmp_path, metadata)
    assert (code, envelope["decision"]) == (3, "error")


def test_damaged_duration_shape_is_exit_3(monkeypatch, capsys, tmp_path):
    metadata = {"extractor_key": "Youtube", "language": "en", "subtitles": {"en": records()}, "duration": []}

    def downloader(_url, _lang, _ext, directory):
        path = directory / "source.en.srt"
        path.write_text(srt_for(healthy_cues()), encoding="utf-8")
        return path

    code, envelope = run_main(monkeypatch, capsys, tmp_path, metadata, downloader=downloader)
    assert (code, envelope["decision"], envelope["reason"]) == (3, "error", "invalid_metadata_shape")


def test_healthy_cli_atomically_publishes_srt_and_envelope(monkeypatch, capsys, tmp_path):
    metadata = {"extractor_key": "Youtube", "language": "en", "subtitles": {"en": records()}, "duration": 120}

    def downloader(_url, _lang, _ext, directory):
        path = directory / "source.en.srt"
        path.write_text(srt_for(healthy_cues()), encoding="utf-8")
        return path

    code, envelope = run_main(monkeypatch, capsys, tmp_path, metadata, downloader=downloader)
    assert code == 0
    assert envelope["window_verification"] == "required"
    assert envelope["track_choice"]["language_key"] == "en"
    assert Path(envelope["srt_path"]).is_file()
    assert list(tmp_path.glob("cc.*.srt")) == [Path(envelope["srt_path"])]
    assert envelope["normalization"] == {
        "applied": False,
        "strategy": "stable_start_v1",
        "input_cue_count": 15,
        "moved_position_count": 0,
    }


def test_cli_reorders_before_atomic_publish(monkeypatch, capsys, tmp_path):
    metadata = {"extractor_key": "Youtube", "language": "en", "subtitles": {"en": records()}, "duration": 480}
    cues = healthy_cues(480)
    cues.append(cues.pop(30))

    def downloader(_url, _lang, _ext, directory):
        path = directory / "source.en.srt"
        path.write_text(srt_for(cues), encoding="utf-8")
        return path

    code, envelope = run_main(monkeypatch, capsys, tmp_path, metadata, downloader=downloader)
    published = Path(envelope["srt_path"])
    assert code == 0
    assert envelope["normalization"]["applied"] is True
    assert envelope["normalization"]["moved_position_count"] > 0
    assert [cue["start"] for cue in cc.parse_srt(published.read_text(encoding="utf-8"))] == sorted(
        cue["start"] for cue in cues
    )


def test_empty_text_cue_is_exit_2_not_environment_error(monkeypatch, capsys, tmp_path):
    metadata = {"extractor_key": "Youtube", "language": "en", "subtitles": {"en": records()}, "duration": 120}

    def downloader(_url, _lang, _ext, directory):
        path = directory / "source.en.srt"
        path.write_text("1\n00:00:00,000 --> 00:00:04,000\n", encoding="utf-8")
        return path

    code, envelope = run_main(monkeypatch, capsys, tmp_path, metadata, downloader=downloader)
    assert (code, envelope["decision"], envelope["reason"]) == (2, "fallback_asr", "timeline_invalid")


def test_normalization_failure_preserves_preexisting_final_srt(monkeypatch, capsys, tmp_path):
    previous = tmp_path / "cc.en.srt"
    previous.write_text("PREV", encoding="utf-8")
    metadata = {"extractor_key": "Youtube", "language": "en", "subtitles": {"en": records()}, "duration": 120}

    def downloader(_url, _lang, _ext, directory):
        path = directory / "source.en.srt"
        path.write_text(srt_for(healthy_cues()), encoding="utf-8")
        return path

    monkeypatch.setattr(cc, "normalize_srt", lambda _text: (_ for _ in ()).throw(OSError("normalize_failed")))
    code, envelope = run_main(monkeypatch, capsys, tmp_path, metadata, downloader=downloader)
    assert (code, envelope["reason"]) == (3, "normalize_failed")
    assert previous.read_text(encoding="utf-8") == "PREV"
    assert not list(tmp_path.glob(".cc-probe-*"))


def test_final_atomic_replace_failure_preserves_preexisting_srt(monkeypatch, capsys, tmp_path):
    previous = tmp_path / "cc.en.srt"
    previous.write_text("PREV", encoding="utf-8")
    metadata = {"extractor_key": "Youtube", "language": "en", "subtitles": {"en": records()}, "duration": 120}

    def downloader(_url, _lang, _ext, directory):
        path = directory / "source.en.srt"
        path.write_text(srt_for(healthy_cues()), encoding="utf-8")
        return path

    real_replace = cc.os.replace

    def fail_final_replace(source, destination):
        if Path(destination) == previous:
            raise OSError("publish_failed")
        return real_replace(source, destination)

    monkeypatch.setattr(cc.os, "replace", fail_final_replace)
    code, envelope = run_main(monkeypatch, capsys, tmp_path, metadata, downloader=downloader)
    assert (code, envelope["reason"]) == (3, "publish_failed")
    assert previous.read_text(encoding="utf-8") == "PREV"
    assert not list(tmp_path.glob(".cc-probe-*"))


def test_rejected_guard_leaves_no_final_srt(monkeypatch, capsys, tmp_path):
    metadata = {"extractor_key": "Youtube", "language": "en", "subtitles": {"en": records()}, "duration": 120}

    def downloader(_url, _lang, _ext, directory):
        path = directory / "source.en.srt"
        path.write_text(srt_for(healthy_cues()[:3]), encoding="utf-8")
        return path

    code, envelope = run_main(monkeypatch, capsys, tmp_path, metadata, downloader=downloader)
    assert (code, envelope["reason"], envelope["srt_path"]) == (2, "tail_coverage_failed", None)
    assert not list(tmp_path.glob("cc.*.srt"))


def test_rejected_guard_preserves_preexisting_final_srt(monkeypatch, capsys, tmp_path):
    previous = tmp_path / "cc.en.srt"
    previous.write_text("PREV", encoding="utf-8")
    metadata = {"extractor_key": "Youtube", "language": "en", "subtitles": {"en": records()}, "duration": 120}

    def downloader(_url, _lang, _ext, directory):
        path = directory / "source.en.srt"
        path.write_text(srt_for(healthy_cues()[:3]), encoding="utf-8")
        return path

    code, _ = run_main(monkeypatch, capsys, tmp_path, metadata, downloader=downloader)
    assert code != 0
    assert previous.read_text(encoding="utf-8") == "PREV"


def test_failure_after_publish_removes_owned_final_srt(monkeypatch, capsys, tmp_path):
    metadata = {"extractor_key": "Youtube", "language": "en", "subtitles": {"en": records()}, "duration": 120}

    def downloader(_url, _lang, _ext, directory):
        path = directory / "source.en.srt"
        path.write_text(srt_for(healthy_cues()), encoding="utf-8")
        return path

    real_envelope = cc._envelope

    def fail_after_publish(decision, *args, **kwargs):
        if decision == "use_cc":
            raise RuntimeError("post_publish_failure")
        return real_envelope(decision, *args, **kwargs)

    monkeypatch.setattr(cc, "_envelope", fail_after_publish)
    code, envelope = run_main(monkeypatch, capsys, tmp_path, metadata, downloader=downloader)
    assert (code, envelope["reason"]) == (3, "post_publish_failure")
    assert not (tmp_path / "cc.en.srt").exists()


def test_parse_args_error_preserves_preexisting_final_srt(capsys, tmp_path):
    previous = tmp_path / "cc.en.srt"
    previous.write_text("PREV", encoding="utf-8")

    code = cc.main(["url", "--out-dir", str(tmp_path), "--min-tail-coverage", "not-a-number"])
    envelope = json.loads(capsys.readouterr().out)

    assert (code, envelope["decision"]) == (3, "error")
    assert previous.read_text(encoding="utf-8") == "PREV"


def test_malformed_srt_is_candidate_rejection_not_environment_error(monkeypatch, capsys, tmp_path):
    metadata = {"extractor_key": "Youtube", "language": "en", "subtitles": {"en": records()}, "duration": 120}

    def downloader(_url, _lang, _ext, directory):
        path = directory / "source.en.srt"
        path.write_text("1\nnot a timestamp --> still not a timestamp\ntext\n", encoding="utf-8")
        return path

    code, envelope = run_main(monkeypatch, capsys, tmp_path, metadata, downloader=downloader)
    assert (code, envelope["reason"], envelope["guards"]["timeline"]["passed"]) == (2, "timeline_invalid", False)
    assert not list(tmp_path.glob("cc.*.srt"))


def test_download_error_is_single_stdout_envelope(monkeypatch, capsys, tmp_path):
    metadata = {"extractor_key": "Youtube", "language": "en", "subtitles": {"en": records()}, "duration": 120}
    code, envelope = run_main(
        monkeypatch,
        capsys,
        tmp_path,
        metadata,
        downloader=lambda *_args: (_ for _ in ()).throw(RuntimeError("network_down")),
    )
    assert (code, envelope["decision"], envelope["reason"]) == (3, "error", "network_down")


def test_real_downloader_escapes_language_and_publishes_selected_track(monkeypatch, capsys, tmp_path):
    metadata = {
        "extractor_key": "Youtube",
        "language": "en-AU",
        "subtitles": {"en-US": records(), "en-GB": records()},
        "duration": 120,
    }
    commands = []

    def fake_run(command):
        commands.append(command)
        escaped_lang = command[command.index("--sub-langs") + 1]
        cues = healthy_cues()
        if escaped_lang == re.escape("en-GB"):
            cues.append({"start": 116.0, "end": 120.0, "text": "selected track"})
        output_dir = Path(command[command.index("-o") + 1]).parent
        (output_dir / "source.srt").write_text(srt_for(cues), encoding="utf-8")

    monkeypatch.setattr(cc, "_run", fake_run)
    code, envelope = run_main(monkeypatch, capsys, tmp_path, metadata)
    assert code == 0
    assert envelope["track_choice"]["language_key"] == "en-GB"
    assert {command[command.index("--sub-langs") + 1] for command in commands} == {
        re.escape("en-US"),
        re.escape("en-GB"),
    }


def test_invalid_track_language_never_reaches_downloader(monkeypatch, capsys, tmp_path):
    metadata = {
        "extractor_key": "Youtube",
        "language": "en-US",
        "subtitles": {"en_US": records()},
        "duration": 120,
    }
    called = False

    def downloader(*_args):
        nonlocal called
        called = True

    code, envelope = run_main(monkeypatch, capsys, tmp_path, metadata, downloader=downloader)
    assert (code, envelope["reason"], called) == (2, "invalid_track_language", False)


def test_same_name_publish_failure_preserves_previous_artifact(monkeypatch, capsys, tmp_path):
    """A run that fails before its final atomic publish must not disturb a
    same-named artifact left by a previous successful run, nor leak staging state."""
    previous = tmp_path / "cc.en.srt"
    previous.write_text("PREV", encoding="utf-8")
    metadata = {"extractor_key": "Youtube", "language": "en", "subtitles": {"en": records()}, "duration": 120}

    def downloader(_url, _lang, _ext, directory):
        path = directory / "source.en.srt"
        path.write_text(srt_for(healthy_cues()), encoding="utf-8")
        return path

    real_envelope = cc._envelope

    def fail_before_publish(decision, *args, **kwargs):
        if decision == "use_cc":
            raise RuntimeError("post_stage_failure")
        return real_envelope(decision, *args, **kwargs)

    monkeypatch.setattr(cc, "_envelope", fail_before_publish)
    code, envelope = run_main(monkeypatch, capsys, tmp_path, metadata, downloader=downloader)

    assert (code, envelope["reason"]) == (3, "post_stage_failure")
    assert previous.read_text(encoding="utf-8") == "PREV"
    assert not list(tmp_path.glob(".cc-probe-*"))
