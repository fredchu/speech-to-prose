from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest


SPEC = importlib.util.spec_from_file_location("cc_probe", Path(__file__).parents[1] / "scripts" / "cc_probe.py")
cc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cc)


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


def test_excessive_overlap_fails_timeline_guard():
    cues = [{**cue, "end": cue["start"] + 10} for cue in healthy_cues()]
    guards, reason = cc.evaluate_guards(cues, 120)
    assert reason == "timeline_invalid"
    assert guards["timeline"]["overlap_ratio"] == 1.0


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
    return code, json.loads(output.out)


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


def test_unsupported_extractor_is_exit_1(monkeypatch, capsys, tmp_path):
    code, envelope = run_main(monkeypatch, capsys, tmp_path, {"extractor_key": "Vimeo", "subtitles": {"en": records()}})
    assert (code, envelope["reason"]) == (1, "extractor_not_supported")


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


def test_rejected_guard_leaves_no_final_srt(monkeypatch, capsys, tmp_path):
    metadata = {"extractor_key": "Youtube", "language": "en", "subtitles": {"en": records()}, "duration": 120}

    def downloader(_url, _lang, _ext, directory):
        path = directory / "source.en.srt"
        path.write_text(srt_for(healthy_cues()[:3]), encoding="utf-8")
        return path

    code, envelope = run_main(monkeypatch, capsys, tmp_path, metadata, downloader=downloader)
    assert (code, envelope["reason"], envelope["srt_path"]) == (2, "tail_coverage_failed", None)
    assert not list(tmp_path.glob("cc.*.srt"))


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
