#!/usr/bin/env python3
"""Select and structurally validate a source-language YouTube subtitle track."""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


# Provisional until calibrated against real forced, highlight, and offset tracks.
DEFAULT_MIN_TAIL_COVERAGE = 0.85
DEFAULT_MAX_HEAD_START_RATIO = 0.05
DEFAULT_MAX_GAP_SEC = 30.0
DEFAULT_MIN_CUES_PER_MIN = 3.0
# 30 visible chars/min only rejects near-empty forced tracks; calibrate with real negative tracks before raising it.
DEFAULT_MIN_CHARS_PER_MIN = 30.0
DEFAULT_MAX_OVERLAP_RATIO = 0.10
# A stray out-of-order cue is common in real uploaded tracks; 1 in 270 was measured
# on a healthy zh-TW track. Tolerate a small fraction, not zero.
DEFAULT_MAX_NON_MONOTONIC_RATIO = 0.02
WINDOW_VERIFICATION = "required"
LANG_RE = re.compile(r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$")
TIME_RE = re.compile(
    r"^\s*(\d+):([0-5]\d):([0-5]\d)[,.](\d{1,3})\s*-->\s*"
    r"(\d+):([0-5]\d):([0-5]\d)[,.](\d{1,3})(?:\s+.*)?$"
)


class CliError(Exception):
    pass


class EnvelopeParser(argparse.ArgumentParser):
    def error(self, message):
        raise CliError(message)


def _run(command: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(command, check=True, capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise RuntimeError(f"missing_executable: {command[0]}") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "command failed").strip().splitlines()[-1]
        raise RuntimeError(detail) from exc


def fetch_metadata(url: str) -> dict:
    """Fetch YouTube metadata without downloading media."""
    result = _run(["yt-dlp", "--skip-download", "--no-playlist", "--no-warnings", "-J", url])
    try:
        metadata = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("invalid_metadata_json") from exc
    if not isinstance(metadata, dict):
        raise RuntimeError("invalid_metadata_shape")
    return metadata


def _normalize_lang(lang: str) -> str:
    return lang.replace("_", "-").lower()


def _language_candidates(subtitles: dict, spoken_lang: str) -> tuple[str, list[str]]:
    target = _normalize_lang(spoken_lang)
    exact = [key for key in subtitles if _normalize_lang(key) == target]
    if exact:
        return "exact", exact
    family = target.split("-", 1)[0]
    related = [key for key in subtitles if _normalize_lang(key).split("-", 1)[0] == family]
    return "family", related


def _format_choice(records: object) -> tuple[str | None, str | None]:
    if not isinstance(records, list) or not records:
        return None, "no_supported_subtitle_format"
    exts = [record.get("ext") for record in records if isinstance(record, dict)]
    names = {(record.get("name") or "") for record in records if isinstance(record, dict)}
    if len(exts) != len(records) or len(set(exts)) != len(exts) or len(names) > 1:
        return None, "ambiguous_track_choice"
    if "srt" in exts:
        return "srt", None
    if "vtt" in exts:
        return "vtt", None
    return None, "no_supported_subtitle_format"


def select_track(subtitles: dict, spoken_lang: str, metrics: dict | None = None) -> dict:
    """Pure track selection from subtitle metadata and optional parsed-track metrics."""
    level, candidates = _language_candidates(subtitles, spoken_lang)
    eliminated = [
        {"language_key": key, "reason": "language_mismatch" if not candidates else f"not_{level}_match"}
        for key in subtitles
        if key not in candidates
    ]
    if not candidates:
        return {"reason": "no_matching_language", "language_key": None, "ext": None, "eliminated": eliminated}

    choices = []
    for key in candidates:
        ext, reason = _format_choice(subtitles[key])
        if reason:
            return {
                "reason": reason,
                "language_key": None,
                "ext": None,
                "eliminated": eliminated + [{"language_key": key, "reason": reason}],
            }
        values = (metrics or {}).get(key, {})
        choices.append((int(values.get("cue_count", 0)), float(values.get("time_span", 0.0)), key, ext))

    choices.sort(key=lambda item: (item[0], item[1]), reverse=True)
    if len(choices) > 1 and choices[0][:2] == choices[1][:2]:
        return {
            "reason": "ambiguous_track_choice",
            "language_key": None,
            "ext": None,
            "eliminated": eliminated,
        }
    _, _, key, ext = choices[0]
    eliminated.extend(
        {"language_key": other, "reason": "lower_cue_count_or_coverage"}
        for _, _, other, _ in choices[1:]
    )
    return {"reason": None, "language_key": key, "ext": ext, "eliminated": eliminated}


def _seconds(parts: tuple[str, ...]) -> float:
    hours, minutes, seconds, millis = parts
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds) + int(millis.ljust(3, "0")) / 1000


def _parse_srt_records(text: str) -> list[dict]:
    records = []
    blocks = [
        block
        for block in re.split(r"\r?\n\s*\r?\n", text.lstrip("\ufeff").strip("\r\n"))
        if block.strip()
    ]
    for original_position, block in enumerate(blocks):
        lines = block.splitlines()
        if len(lines) < 3 or not lines[0].strip().isdigit() or not any(line.strip() for line in lines[2:]):
            raise ValueError("malformed_srt_block")
        match = TIME_RE.match(lines[1])
        if not match:
            raise ValueError("malformed_srt_timing")
        start, end = _seconds(match.groups()[:4]), _seconds(match.groups()[4:])
        if start >= end:
            raise ValueError("malformed_srt_interval")
        records.append(
            {
                "original_position": original_position,
                "start": start,
                "end": end,
                "timing_line": lines[1],
                "body_lines": lines[2:],
                "text": " ".join(line.strip() for line in lines[2:]),
            }
        )
    if not records:
        raise ValueError("no_cues")
    return records


def parse_srt(text: str) -> list[dict]:
    """Parse non-empty SRT cues using the same structural contract as content verification."""
    return [
        {"start": record["start"], "end": record["end"], "text": record["text"]}
        for record in _parse_srt_records(text)
    ]


def _temporal_view(cues: list[dict]) -> list[dict]:
    """Return the stable start-time view used by guards and publication."""
    return sorted(cues, key=lambda cue: cue["start"])


def normalize_srt(text: str) -> tuple[str, dict]:
    """Stable-sort cues by start while preserving timing and body lines verbatim."""
    ordered = _temporal_view(_parse_srt_records(text))
    moved = sum(record["original_position"] != position for position, record in enumerate(ordered))
    newline = "\r\n" if "\r\n" in text else "\n"
    rendered = ("\ufeff" if text.startswith("\ufeff") else "") + (newline * 2).join(
        f"{index}{newline}{record['timing_line']}{newline}" + newline.join(record["body_lines"])
        for index, record in enumerate(ordered, 1)
    ) + newline
    return rendered, {
        "applied": moved > 0,
        "strategy": "stable_start_v1",
        "input_cue_count": len(ordered),
        "moved_position_count": moved,
    }


def track_metrics(cues: list[dict]) -> dict:
    return {
        "cue_count": len(cues),
        "time_span": max(0.0, max(cue["end"] for cue in cues) - min(cue["start"] for cue in cues)),
    }


def evaluate_guards(
    cues: list[dict],
    duration: float,
    *,
    min_tail_coverage: float = DEFAULT_MIN_TAIL_COVERAGE,
    max_head_start_ratio: float = DEFAULT_MAX_HEAD_START_RATIO,
    max_gap_sec: float = DEFAULT_MAX_GAP_SEC,
    min_cues_per_min: float = DEFAULT_MIN_CUES_PER_MIN,
    min_chars_per_min: float = DEFAULT_MIN_CHARS_PER_MIN,
    max_overlap_ratio: float = DEFAULT_MAX_OVERLAP_RATIO,
    max_non_monotonic_ratio: float = DEFAULT_MAX_NON_MONOTONIC_RATIO,
) -> tuple[dict, str | None]:
    """Pure structural checks for a parsed cue list."""
    if not cues or not math.isfinite(duration) or duration <= 0:
        return {"input": {"cue_count": len(cues), "duration_sec": duration, "passed": False}}, "invalid_guard_input"

    file_pairs = list(zip(cues, cues[1:]))
    temporal = _temporal_view(cues)
    temporal_pairs = list(zip(temporal, temporal[1:]))
    intervals_valid = all(cue["start"] < cue["end"] for cue in cues)
    # Ratio, not all-or-nothing: real tracks carry the occasional stray cue placed
    # out of file order. One such cue in 270 must not veto an otherwise complete
    # track; accepted tracks are normalized before publication.
    non_monotonic_ratio = sum(
        current["start"] < previous["start"] for previous, current in file_pairs
    ) / max(1, len(file_pairs))
    monotonic = non_monotonic_ratio <= max_non_monotonic_ratio
    overlap_ratio = sum(
        current["start"] < previous["end"] for previous, current in temporal_pairs
    ) / max(1, len(temporal_pairs))
    head = temporal[0]["start"] / duration
    tail = max(cue["end"] for cue in temporal) / duration
    max_gap = max(
        (max(0.0, current["start"] - previous["end"]) for previous, current in temporal_pairs),
        default=0.0,
    )
    density = len(cues) / (duration / 60.0)
    char_density = sum(len(re.sub(r"\s+", "", cue["text"])) for cue in cues) / (duration / 60.0)
    timeline_passed = intervals_valid and monotonic and overlap_ratio <= max_overlap_ratio

    guards = {
        "tail_coverage": {"value": round(tail, 6), "minimum": min_tail_coverage, "passed": tail >= min_tail_coverage},
        "head_start_ratio": {"value": round(head, 6), "maximum": max_head_start_ratio, "passed": head <= max_head_start_ratio},
        "max_internal_gap_sec": {"value": round(max_gap, 3), "maximum": max_gap_sec, "passed": max_gap <= max_gap_sec},
        "cues_per_min": {"value": round(density, 3), "minimum": min_cues_per_min, "passed": density >= min_cues_per_min},
        "chars_per_min": {"value": round(char_density, 3), "minimum": min_chars_per_min, "passed": char_density >= min_chars_per_min},
        "timeline": {
            "intervals_valid": intervals_valid,
            "monotonic": monotonic,
            "non_monotonic_ratio": round(non_monotonic_ratio, 6),
            "max_non_monotonic_ratio": max_non_monotonic_ratio,
            "overlap_ratio": round(overlap_ratio, 6),
            "max_overlap_ratio": max_overlap_ratio,
            "passed": timeline_passed,
        },
    }
    reasons = [
        ("timeline", "timeline_invalid"),
        ("tail_coverage", "tail_coverage_failed"),
        ("head_start_ratio", "head_coverage_failed"),
        ("max_internal_gap_sec", "max_internal_gap_failed"),
        ("cues_per_min", "cue_density_failed"),
        ("chars_per_min", "char_density_failed"),
    ]
    return guards, next((reason for key, reason in reasons if not guards[key]["passed"]), None)


def download_subtitle(url: str, lang: str, ext: str, directory: Path) -> Path:
    """Download subtitle text only and convert it to SRT."""
    if not LANG_RE.fullmatch(lang):
        raise ValueError("invalid_track_language")
    template = str(directory / "source.%(ext)s")
    _run(
        [
            "yt-dlp",
            "--skip-download",
            "--no-playlist",
            "--no-warnings",
            "--write-subs",
            "--sub-langs",
            re.escape(lang),
            "--sub-format",
            ext,
            "--convert-subs",
            "srt",
            "-o",
            template,
            url,
        ]
    )
    paths = list(directory.glob("*.srt"))
    if len(paths) != 1:
        raise RuntimeError("subtitle_download_missing_or_ambiguous")
    return paths[0]


def _envelope(
    decision: str,
    reason: str,
    exit_code: int,
    lang: str | None,
    track_choice=None,
    guards=None,
    srt_path=None,
    normalization=None,
) -> dict:
    return {
        "decision": decision,
        "reason": reason,
        "exit_code": exit_code,
        "lang": lang,
        "track_choice": track_choice or {"language_key": None, "ext": None, "eliminated": []},
        "guards": guards or {},
        "srt_path": srt_path,
        "window_verification": WINDOW_VERIFICATION,
        "normalization": normalization or {
            "applied": False,
            "strategy": "stable_start_v1",
            "input_cue_count": 0,
            "moved_position_count": 0,
        },
    }


def _validate_thresholds(args) -> None:
    bounded = (("min_tail_coverage", args.min_tail_coverage), ("max_head_start_ratio", args.max_head_start_ratio), ("max_overlap_ratio", args.max_overlap_ratio))
    thresholds = bounded + (("max_gap_sec", args.max_gap_sec), ("min_cues_per_min", args.min_cues_per_min), ("min_chars_per_min", args.min_chars_per_min))
    if any(not math.isfinite(value) for _, value in thresholds):
        raise CliError("thresholds must be finite")
    if any(not 0 <= value <= 1 for _, value in bounded):
        raise CliError("coverage and ratio thresholds must be between 0 and 1")
    if args.max_gap_sec < 0 or args.min_cues_per_min < 0 or args.min_chars_per_min < 0:
        raise CliError("gap and density thresholds must be non-negative")


def probe(args) -> tuple[int, dict]:
    _validate_thresholds(args)
    metadata = fetch_metadata(args.url)
    if not isinstance(metadata, dict):
        raise RuntimeError("invalid_metadata_shape")
    extractor = metadata.get("extractor_key")
    if not isinstance(extractor, str):
        raise RuntimeError("invalid_metadata_shape")
    if "subtitles" not in metadata or not isinstance(metadata["subtitles"], dict):
        raise RuntimeError("invalid_subtitles_shape")
    subtitles = metadata["subtitles"]
    if any(not isinstance(key, str) for key in subtitles):
        raise RuntimeError("invalid_subtitles_shape")
    if extractor != "Youtube":
        return 2, _envelope("fallback_asr", "extractor_not_supported", 2, args.spoken_lang)
    if not subtitles:
        return 1, _envelope("fallback_asr", "no_candidate_tracks", 1, args.spoken_lang)

    lang = args.spoken_lang if args.spoken_lang is not None else metadata.get("language")
    if lang is None or isinstance(lang, str) and not lang.strip():
        return 2, _envelope("fallback_asr", "spoken_language_unknown", 2, None)
    if not isinstance(lang, str):
        raise RuntimeError("invalid_metadata_shape")
    lang = lang.strip()
    if not LANG_RE.fullmatch(lang):
        return 2, _envelope("fallback_asr", "invalid_spoken_language", 2, lang)

    _, candidate_keys = _language_candidates(subtitles, lang)
    if not candidate_keys:
        choice = select_track(subtitles, lang)
        return 2, _envelope("fallback_asr", choice["reason"], 2, lang, choice)

    out_dir = Path(args.out_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    downloaded = {}
    metrics = {}
    staged_paths: set[Path] = set()
    # mkdtemp + ignore_errors rmtree (not TemporaryDirectory): its cleanup can raise
    # *after* a successful publish, which would then delete the just-published artifact.
    temp_root = Path(tempfile.mkdtemp(prefix=".cc-probe-", dir=out_dir))
    try:
        for index, key in enumerate(candidate_keys):
            if not isinstance(key, str) or not LANG_RE.fullmatch(key):
                choice = {"reason": "invalid_track_language", "language_key": key, "ext": None, "eliminated": []}
                return 2, _envelope("fallback_asr", "invalid_track_language", 2, lang, choice)
            ext, reason = _format_choice(subtitles[key])
            if reason or ext is None:
                choice = select_track(subtitles, lang)
                return 2, _envelope("fallback_asr", reason or "no_supported_subtitle_format", 2, lang, choice)
            candidate_dir = temp_root / str(index)
            candidate_dir.mkdir()
            path = download_subtitle(args.url, key, ext, candidate_dir)
            try:
                cues = parse_srt(path.read_text(encoding="utf-8"))
            except ValueError as exc:
                choice = {"reason": "timeline_invalid", "language_key": key, "ext": ext, "eliminated": []}
                guards = {"timeline": {"passed": False, "error": str(exc)}}
                return 2, _envelope("fallback_asr", "timeline_invalid", 2, lang, choice, guards)
            downloaded[key] = (path, cues)
            metrics[key] = track_metrics(cues)

        choice = select_track(subtitles, lang, metrics)
        if choice["reason"]:
            return 2, _envelope("fallback_asr", choice["reason"], 2, lang, choice)
        selected_path, cues = downloaded[choice["language_key"]]
        duration = metadata.get("duration")
        if isinstance(duration, bool) or not isinstance(duration, (int, float)):
            raise RuntimeError("invalid_metadata_shape")
        guards, reason = evaluate_guards(
            cues,
            float(duration),
            min_tail_coverage=args.min_tail_coverage,
            max_head_start_ratio=args.max_head_start_ratio,
            max_gap_sec=args.max_gap_sec,
            min_cues_per_min=args.min_cues_per_min,
            min_chars_per_min=args.min_chars_per_min,
            max_overlap_ratio=args.max_overlap_ratio,
        )
        if reason:
            return 2, _envelope("fallback_asr", reason, 2, lang, choice, guards)

        safe_lang = choice["language_key"]
        if not LANG_RE.fullmatch(safe_lang):
            return 2, _envelope("fallback_asr", "invalid_track_language", 2, lang, choice, guards)
        final_path = out_dir / f"cc.{safe_lang}.srt"
        normalized_srt, normalization = normalize_srt(selected_path.read_bytes().decode("utf-8"))
        selected_path.write_text(normalized_srt, encoding="utf-8")
        # Publish must be the last fallible act: anything that can raise *after*
        # os.replace would trip the cleanup in main() and delete a same-named
        # artifact from a previous successful run that we just overwrote.
        # So stage into out_dir, build the envelope, drop the temp dir, and only
        # then swap into place -- leaving nothing but `return` after the publish.
        # A published file has passed every guard, so it is always valid and is
        # never auto-deleted -- only the staging copy is tracked for cleanup.
        # The pid keeps concurrent runs on one out_dir off each other's staged path.
        staged_path = out_dir / f".cc-probe-staged.{os.getpid()}.{safe_lang}.srt"
        os.replace(selected_path, staged_path)
        staged_paths.add(staged_path)
        envelope = _envelope(
            "use_cc", "usable", 0, lang, choice, guards, str(final_path), normalization
        )
        shutil.rmtree(temp_root, ignore_errors=True)
        os.replace(staged_path, final_path)
        return 0, envelope
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)
        for stale in staged_paths:
            try:
                stale.unlink(missing_ok=True)
            except OSError:
                pass


def build_parser() -> argparse.ArgumentParser:
    provisional = "provisional; calibrate against real negative tracks"
    parser = EnvelopeParser(description="Probe a YouTube source-language subtitle track without downloading media")
    parser.add_argument("url")
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--spoken-lang", help="known spoken BCP-47 language (overrides metadata)")
    parser.add_argument("--min-tail-coverage", type=float, default=DEFAULT_MIN_TAIL_COVERAGE, help=f"minimum latest-end/duration ratio ({provisional})")
    parser.add_argument("--max-head-start-ratio", type=float, default=DEFAULT_MAX_HEAD_START_RATIO, help=f"maximum earliest-start/duration ratio ({provisional})")
    parser.add_argument("--max-gap-sec", type=float, default=DEFAULT_MAX_GAP_SEC, help=f"maximum internal subtitle gap ({provisional})")
    parser.add_argument("--min-cues-per-min", type=float, default=DEFAULT_MIN_CUES_PER_MIN, help=f"minimum cue density ({provisional})")
    parser.add_argument("--min-chars-per-min", type=float, default=DEFAULT_MIN_CHARS_PER_MIN, help=f"minimum visible-character density ({provisional})")
    parser.add_argument("--max-overlap-ratio", type=float, default=DEFAULT_MAX_OVERLAP_RATIO, help=f"maximum adjacent-cue overlap ratio ({provisional})")
    return parser


def main(argv: list[str] | None = None) -> int:
    # No artifact cleanup here by design: probe() stages into out_dir and publishes
    # with a single atomic os.replace as its last fallible act, so a failed run can
    # never leave a partial cc.<lang>.srt behind, and a published one is always valid.
    try:
        code, envelope = probe(build_parser().parse_args(argv))
    except (CliError, OSError, RuntimeError, TypeError, ValueError) as exc:
        code = 3
        envelope = _envelope("error", str(exc), code, None)
    print(json.dumps(envelope, ensure_ascii=False, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
