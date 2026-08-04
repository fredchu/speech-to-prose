#!/usr/bin/env python3
"""Verify subtitle content against short ASR windows from a complete audio file."""
from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

try:
    import opencc
except ImportError:
    opencc = None


DEFAULT_WINDOWS = 3
DEFAULT_WINDOW_SEC = 25.0
DEFAULT_MIN_OVERLAP = 0.5
DEFAULT_EDGE_RATIO = 0.05
MAX_ATTEMPTS_PER_REGION = 3
MIN_DISTINCT_NGRAMS = 3
MAX_NO_SPEECH_PROB = 0.6
MIN_AVG_LOGPROB = -1.0
MIN_VOICED_SEC = 1.0
MODEL = "mlx-community/whisper-large-v3-mlx"
NORMALIZATION = "opencc_s2twp+unicode_casefold"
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


_OPENCC = opencc.OpenCC("s2twp") if opencc is not None else None


def _run(command: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(command, check=True, capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise RuntimeError(f"missing_executable: {command[0]}") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        raise RuntimeError(detail.splitlines()[-1] if detail else "command failed") from exc


def _seconds(parts: tuple[str, ...]) -> float:
    hours, minutes, seconds, millis = parts
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds) + int(millis.ljust(3, "0")) / 1000


def parse_srt(text: str) -> list[dict]:
    cues = []
    blocks = [
        block
        for block in re.split(r"\r?\n\s*\r?\n", text.lstrip("\ufeff").strip("\r\n"))
        if block.strip()
    ]
    for block in blocks:
        lines = block.splitlines()
        if len(lines) < 3 or not lines[0].strip().isdigit() or not any(line.strip() for line in lines[2:]):
            raise ValueError("malformed_srt_block")
        match = TIME_RE.match(lines[1])
        if not match:
            raise ValueError("malformed_srt_timing")
        start, end = _seconds(match.groups()[:4]), _seconds(match.groups()[4:])
        if start >= end:
            raise ValueError("malformed_srt_interval")
        cues.append({"start": start, "end": end, "text": " ".join(line.strip() for line in lines[2:])})
    if not cues:
        raise ValueError("no_cues")
    # Sort instead of rejecting: cues are only ever looked up by time range here, so
    # file order carries no meaning. Judging track structure belongs to cc_probe --
    # rejecting here made the two scripts disagree, and a real zh-TW track with one
    # stray out-of-order cue in 270 stalled the whole CC path with a bogus exit 3.
    cues.sort(key=lambda cue: cue["start"])
    return cues


def calculate_windows(duration: float, count: int = DEFAULT_WINDOWS, window_sec: float = DEFAULT_WINDOW_SEC, edge_ratio: float = DEFAULT_EDGE_RATIO) -> list[tuple[float, float]]:
    """Return evenly spaced, bounded windows; short inputs may overlap."""
    if not math.isfinite(duration) or duration <= 0 or count <= 0 or not math.isfinite(window_sec) or window_sec <= 0:
        raise ValueError("invalid_window_input")
    if not math.isfinite(edge_ratio) or not 0 <= edge_ratio < 0.5:
        raise ValueError("invalid_edge_ratio")
    length = min(window_sec, duration)
    # fixed uniform windows are the v1 ceiling; make placement adaptive only after negative-sample calibration.
    edge = min(duration * edge_ratio, (duration - length) / 2)
    first, last = edge, duration - edge - length
    starts = [(duration - length) / 2] if count == 1 else [first + (last - first) * index / (count - 1) for index in range(count)]
    return [(round(start, 6), round(min(duration, start + length), 6)) for start in starts]


def cc_text_for_window(cues: list[dict], start_sec: float, end_sec: float) -> str:
    return " ".join(cue["text"] for cue in cues if cue["start"] < end_sec and cue["end"] > start_sec).strip()


def _is_cjk(char: str) -> bool:
    code = ord(char)
    return (
        0x3400 <= code <= 0x4DBF
        or 0x4E00 <= code <= 0x9FFF
        or 0xF900 <= code <= 0xFAFF
        or 0x20000 <= code <= 0x2EBEF
        or 0x3040 <= code <= 0x30FF
        or 0xAC00 <= code <= 0xD7AF
    )


def _is_han(char: str) -> bool:
    code = ord(char)
    return 0x3400 <= code <= 0x4DBF or 0x4E00 <= code <= 0x9FFF or 0xF900 <= code <= 0xFAFF or 0x20000 <= code <= 0x2EBEF


def _is_latin(char: str) -> bool:
    return char.isalpha() and "LATIN" in unicodedata.name(char, "")


def normalize_text(text: str) -> str:
    """Canonicalize Chinese, then keep CJK/Latin/numbers and casefold Latin."""
    if any(_is_han(char) for char in text):
        if _OPENCC is None:
            raise RuntimeError("opencc_unavailable_for_chinese_normalization")
        text = _OPENCC.convert(text)
    output = []
    for char in text:
        if _is_cjk(char) or unicodedata.category(char).startswith("N"):
            output.append(char)
        elif _is_latin(char):
            output.append(char.casefold())
        else:
            output.append(" ")
    return " ".join("".join(output).split())


def _latin_tokens(normalized: str) -> list[str]:
    tokens, current = [], []
    for char in normalized:
        if _is_latin(char) or unicodedata.category(char).startswith("N"):
            current.append(char)
        elif current:
            tokens.append("".join(current))
            current = []
    if current:
        tokens.append("".join(current))
    return tokens


def _ngrams(items, size: int) -> list:
    return [tuple(items[index : index + size]) for index in range(len(items) - size + 1)]


def _ngram_details(asr_text: str, cc_text: str) -> tuple[float, str, int]:
    asr, cc = normalize_text(asr_text), normalize_text(cc_text)
    cjk = sum(_is_cjk(char) for char in asr)
    latin = sum(_is_latin(char) for char in asr)
    if cjk > latin:
        mode = "cjk_char_3gram"
        asr_grams = _ngrams(asr.replace(" ", ""), 3)
        cc_grams = set(_ngrams(cc.replace(" ", ""), 3))
    else:
        mode = "latin_word_2gram"
        asr_grams = _ngrams(_latin_tokens(asr), 2)
        cc_grams = set(_ngrams(_latin_tokens(cc), 2))
    if not asr_grams:
        raise ValueError("insufficient_asr_text")
    distinct = len(set(asr_grams))
    if distinct < MIN_DISTINCT_NGRAMS:
        raise ValueError(f"insufficient_distinct_ngrams:{distinct}<{MIN_DISTINCT_NGRAMS}")
    return sum(gram in cc_grams for gram in asr_grams) / len(asr_grams), mode, distinct


def ngram_overlap(asr_text: str, cc_text: str) -> tuple[float, str]:
    """Return ASR-in-CC containment after requiring non-trivial evidence."""
    overlap, mode, _distinct = _ngram_details(asr_text, cc_text)
    return overlap, mode


def _unsupported_script(text: str) -> bool:
    return any(char.isalpha() and not (_is_cjk(char) or _is_latin(char)) for char in text)


def _cue_is_rich(text: str) -> bool:
    try:
        _ngram_details(text, text)
        return True
    except ValueError:
        return False


def candidate_windows(
    cues: list[dict], duration: float, count: int, window_sec: float, edge_ratio: float
) -> list[list[tuple[float, float, str]]]:
    """Find up to three cue-rich windows near each head/middle/tail anchor."""
    nominal = calculate_windows(duration, count, window_sec, edge_ratio)
    if duration <= min(window_sec, duration) * count:
        return [[(*span, cc_text_for_window(cues, *span))] if _cue_is_rich(cc_text_for_window(cues, *span)) else [] for span in nominal]
    centers = [(start + end) / 2 for start, end in nominal]
    boundaries = [0.0] + [(left + right) / 2 for left, right in zip(centers, centers[1:])] + [duration]
    groups = []
    length = min(window_sec, duration)
    for index, (nominal_start, _nominal_end) in enumerate(nominal):
        lower = boundaries[index]
        upper = max(lower, boundaries[index + 1] - length)
        starts = [nominal_start]
        for cue in cues:
            midpoint = (cue["start"] + cue["end"]) / 2
            if boundaries[index] <= midpoint <= boundaries[index + 1]:
                starts.append(min(max(midpoint - length / 2, lower), upper))
        starts = sorted(set(round(start, 6) for start in starts), key=lambda start: abs(start - nominal_start))
        candidates = []
        for start in starts:
            end = min(duration, start + length)
            text = cc_text_for_window(cues, start, end)
            if _cue_is_rich(text) and all(abs(start - existing[0]) >= length / 2 for existing in candidates):
                candidates.append((start, end, text))
            if len(candidates) == MAX_ATTEMPTS_PER_REGION:
                break
        groups.append(candidates)
    return groups


def cut_audio_window(audio_path: Path, output_path: Path, start_sec: float, end_sec: float) -> None:
    """Cut one exact window with ffmpeg; kept separate for test substitution."""
    _run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(audio_path),
            "-ss",
            f"{start_sec:.6f}",
            "-t",
            f"{end_sec - start_sec:.6f}",
            "-vn",
            str(output_path),
        ]
    )
    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise RuntimeError("audio_window_missing")


def run_asr(audio_path: Path, output_dir: Path, output_name: str, lang: str | None = None) -> dict:
    """Transcribe one window with mlx_whisper; kept separate for test substitution."""
    command = [
        "mlx_whisper",
        str(audio_path),
        "--model",
        MODEL,
        "--output-format",
        "json",
        "--output-dir",
        str(output_dir),
        "--output-name",
        output_name,
    ]
    if lang is not None:
        # mlx_whisper accepts language codes, not locale/script BCP-47 tags.
        command.extend(["--language", lang.split("-", 1)[0].lower()])
    _run(command)
    output_path = output_dir / f"{output_name}.json"
    if not output_path.is_file():
        raise RuntimeError("asr_output_missing")
    try:
        payload = json.loads(output_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise RuntimeError("asr_output_invalid_json") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("text"), str) or not isinstance(payload.get("segments"), list):
        raise RuntimeError("asr_output_invalid_schema")
    return payload


def _asr_evidence(payload: dict, cc_text: str) -> tuple[dict | None, str | None]:
    text = payload["text"].strip()
    if _unsupported_script(text):
        return None, "unsupported_asr_script"
    voiced_sec = 0.0
    voiced_text = []
    for segment in payload["segments"]:
        if not isinstance(segment, dict):
            return None, "invalid_asr_segment"
        probability = segment.get("no_speech_prob")
        average_logprob = segment.get("avg_logprob")
        start, end = segment.get("start"), segment.get("end")
        if not all(
            isinstance(value, (int, float)) and math.isfinite(value)
            for value in (probability, average_logprob, start, end)
        ):
            return None, "missing_asr_speech_metadata"
        segment_text = str(segment.get("text", ""))
        # Both signals must agree. A confident hallucination is the failure mode
        # this guard exists to catch: 25s of digital silence transcribes as a
        # fluent Chinese sentence with no_speech_prob=0.78 *and* avg_logprob=-0.07,
        # so trusting either signal alone (OR) lets it count as evidence.
        if (
            probability < MAX_NO_SPEECH_PROB
            and average_logprob >= MIN_AVG_LOGPROB
            and end > start
            and normalize_text(segment_text)
        ):
            voiced_sec += end - start
            voiced_text.append(segment_text)
    if voiced_sec < MIN_VOICED_SEC:
        return None, f"voiced_audio_too_short:{round(voiced_sec, 3)}<{MIN_VOICED_SEC}"
    text = " ".join(voiced_text)
    try:
        overlap, mode, distinct = _ngram_details(text, cc_text)
    except ValueError as exc:
        return None, str(exc)
    return {
        "overlap": round(overlap, 6),
        "mode": mode,
        "distinct_asr_ngrams": distinct,
        "voiced_sec": round(voiced_sec, 3),
        "asr_chars": len(normalize_text(text).replace(" ", "")),
    }, None


def _envelope(decision: str, reason: str, exit_code: int, windows=None, min_overlap: float = DEFAULT_MIN_OVERLAP) -> dict:
    return {
        "decision": decision,
        "reason": reason,
        "exit_code": exit_code,
        "windows": windows or [],
        "min_overlap": min_overlap,
        "normalization": NORMALIZATION,
    }


def _validate_args(args) -> None:
    if args.windows <= 0:
        raise CliError("windows must be positive")
    if not math.isfinite(args.duration) or args.duration <= 0:
        raise CliError("duration must be finite and positive")
    if not math.isfinite(args.window_sec) or args.window_sec <= 0:
        raise CliError("window-sec must be finite and positive")
    if not math.isfinite(args.min_overlap) or not 0 <= args.min_overlap <= 1:
        raise CliError("min-overlap must be between 0 and 1")
    if not math.isfinite(args.edge_ratio) or not 0 <= args.edge_ratio < 0.5:
        raise CliError("edge-ratio must be between 0 and 0.5")
    if args.lang is not None and not LANG_RE.fullmatch(args.lang):
        raise CliError("lang must be a BCP-47 tag")


def verify(args) -> tuple[int, dict]:
    _validate_args(args)
    srt_path, audio_path = Path(args.srt).expanduser(), Path(args.audio).expanduser()
    if not srt_path.is_file():
        raise RuntimeError("srt_not_readable")
    if not audio_path.is_file():
        raise RuntimeError("audio_not_readable")
    try:
        cues = parse_srt(srt_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        return 2, _envelope("fallback_asr", f"invalid_srt:{exc}", 2, min_overlap=args.min_overlap)
    if _unsupported_script(" ".join(cue["text"] for cue in cues)):
        return 2, _envelope("fallback_asr", "unsupported_cc_script:only_cjk_latin_supported", 2, min_overlap=args.min_overlap)
    nominal = calculate_windows(args.duration, args.windows, args.window_sec, args.edge_ratio)
    groups = candidate_windows(cues, args.duration, args.windows, args.window_sec, args.edge_ratio)
    missing = next((index for index, group in enumerate(groups, 1) if not group), None)
    if missing is not None:
        windows = [
            {
                "start_sec": start,
                "end_sec": end,
                "overlap": None,
                "passed": False,
                "attempts": 0,
                "evidence": "no_cue_rich_window",
                "asr_chars": 0,
                "cc_chars": len(normalize_text(cc_text_for_window(cues, start, end)).replace(" ", "")),
            }
            for start, end in nominal
        ]
        return 2, _envelope("fallback_asr", f"window_{missing}_no_cue_rich_window", 2, windows, args.min_overlap)

    temp_root = Path(tempfile.mkdtemp(prefix=".cc-verify-windows-"))
    results = []
    try:
        for index, candidates in enumerate(groups, 1):
            result = None
            last_reason = "insufficient_asr_evidence"
            for attempt, (start, end, cc_text) in enumerate(candidates, 1):
                clip = temp_root / f"window_{index}_{attempt}.wav"
                cut_audio_window(audio_path, clip, start, end)
                payload = run_asr(clip, temp_root, f"window_{index}_{attempt}", args.lang)
                evidence, last_reason = _asr_evidence(payload, cc_text)
                if evidence is None:
                    result = {
                        "start_sec": start, "end_sec": end, "overlap": None, "passed": False,
                        "attempts": attempt, "evidence": last_reason,
                        "asr_chars": len(normalize_text(payload["text"]).replace(" ", "")),
                        "cc_chars": len(normalize_text(cc_text).replace(" ", "")),
                    }
                    if last_reason == "unsupported_asr_script":
                        break
                    continue
                result = {
                    "start_sec": start, "end_sec": end, "overlap": evidence["overlap"],
                    "passed": evidence["overlap"] >= args.min_overlap, "attempts": attempt,
                    "evidence": "sufficient", "asr_chars": evidence["asr_chars"],
                    "cc_chars": len(normalize_text(cc_text).replace(" ", "")),
                    "ngram_mode": evidence["mode"], "distinct_asr_ngrams": evidence["distinct_asr_ngrams"],
                    "voiced_sec": evidence["voiced_sec"],
                }
                break
            results.append(result)
        failed = next((index for index, result in enumerate(results, 1) if not result["passed"]), None)
        if failed is not None:
            failed_result = results[failed - 1]
            actual = failed_result["overlap"]
            reason = (f"window_{failed}_insufficient_asr_evidence:{failed_result['evidence']}" if actual is None
                      else f"window_{failed}_overlap_below_minimum:{actual}<{args.min_overlap}")
            return 2, _envelope("fallback_asr", reason, 2, results, args.min_overlap)
        return 0, _envelope("use_cc", "verified", 0, results, args.min_overlap)
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)


def build_parser() -> argparse.ArgumentParser:
    provisional = "provisional; calibrate against real negative tracks"
    parser = EnvelopeParser(description="Verify subtitle content against evenly spaced audio windows")
    parser.add_argument("--srt", required=True)
    parser.add_argument("--audio", required=True)
    parser.add_argument("--duration", required=True, type=float)
    parser.add_argument("--windows", type=int, default=DEFAULT_WINDOWS)
    parser.add_argument("--window-sec", type=float, default=DEFAULT_WINDOW_SEC)
    parser.add_argument("--min-overlap", type=float, default=DEFAULT_MIN_OVERLAP, help=f"minimum ASR-in-CC containment ({provisional})")
    parser.add_argument("--lang", help="BCP-47 language; only CJK/Latin-script evidence is supported")
    parser.add_argument("--edge-ratio", type=float, default=DEFAULT_EDGE_RATIO, help=f"fraction avoided at each edge when possible ({provisional})")
    return parser


def main(argv: list[str] | None = None) -> int:
    min_overlap = DEFAULT_MIN_OVERLAP
    try:
        args = build_parser().parse_args(argv)
        if math.isfinite(args.min_overlap) and 0 <= args.min_overlap <= 1:
            min_overlap = args.min_overlap
        code, envelope = verify(args)
    except (CliError, OSError, RuntimeError, TypeError, ValueError) as exc:
        code = 3
        envelope = _envelope("error", str(exc), code, min_overlap=min_overlap)
    print(json.dumps(envelope, ensure_ascii=False, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
