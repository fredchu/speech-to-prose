#!/usr/bin/env python3
"""Isolated local English Cohere runner (mlx-audio, verbatim, no prompt).

Timestamp grouping adapted from srt-skill's cohere_fallback.py. Kept here so
English transcription does not depend on another skill's deployment/defaults.
"""
import argparse
import math
from pathlib import Path
import re
import wave

MIN_MS = 300
MAX_GAP_MS = 800
MAX_CUE_MS = 8000
SOFT_CUE_MS = 6000
SOFT_CHARS = 100


def _join_text(left, right):
    """Join independent English segments/cues, never concatenate their words.

    Within a segment we keep exact slices; between segments use one space,
    except before closing punctuation. Empty sides add no separator.
    """
    left, right = left.rstrip(), right.lstrip()
    if not left or not right:
        return left or right
    return left + ("" if right[0] in ",.;:!?)]}" else " ") + right


def _combined_text(parts):
    text = ""
    for part in parts:
        text = _join_text(text, part)
    return text


def _normalized(text):
    # Retain word boundaries: removing all whitespace would hide orNot/time.So.
    return " ".join(text.split()).casefold()


def _number(value):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("non-finite Cohere timestamp")
    return round(value * 1000)


def _anchors(text, words):
    # Match ORIGINAL text with whole lexical edges; 'in' must not anchor to
    # someth[in]g when a backend word was omitted. Internal whitespace may vary.
    cursor = 0
    anchors = []
    for word in words:
        token = (word.get("text") or word.get("word", "")).strip()
        if not token:
            continue
        pattern = r"\s+".join(re.escape(part) for part in token.split())
        if token[0].isalnum():
            pattern = r"(?<!\w)" + pattern
        if token[-1].isalnum():
            pattern += r"(?!\w)"
        match = re.compile(pattern, re.IGNORECASE).search(text, cursor)
        if match is None:
            continue
        start, end = _number(word["start"]), _number(word["end"])
        if start < 0 or end < start:
            raise ValueError("invalid Cohere word timestamp")
        anchors.append((match.start(), match.end(), start, end))
        cursor = match.end()
    return anchors


def _segment_cues(segment, audio_end):
    text = segment.get("text", "").strip()
    if not text:
        return []
    low, high = _number(segment["start"]), _number(segment["end"])
    if audio_end is not None:
        high = min(high, audio_end)
    if low < 0 or high <= low:
        raise ValueError("invalid Cohere segment bounds")
    anchors = _anchors(text, segment.get("words") or [])
    if not anchors:
        # Short timestamped segments can be used as-is; a failed alignment must
        # not silently produce a 34-second subtitle.
        if high - low > MAX_CUE_MS:
            raise ValueError("Cohere long segment has no usable word alignment")
        return [[low, high, text, low, high]]
    if any(start < low - 100 or end > high + 100 for _, _, start, end in anchors):
        raise ValueError("Cohere word outside segment/audio bounds")

    # Only split at whitespace boundaries: ASCII punctuation inside 10,000,
    # 12:30, URLs, contractions, etc. remains part of the original token.
    candidates = sorted({m.end() for m in re.finditer(r"\s+", text)} | {len(text)})
    boundaries = [0]
    base = 0
    while base < len(text):
        options = []
        for right in candidates:
            if right <= base:
                continue
            matching = [a for a in anchors if a[0] < right and a[1] > base]
            if not matching:
                continue
            duration = max(a[3] for a in matching) - min(a[2] for a in matching)
            if duration > MAX_CUE_MS:
                continue
            chunk = text[base:right].rstrip()
            # Sentence endings are preferred; commas are only long-clause
            # escape hatches, never unconditional split points.
            sentence = bool(re.search(r"[.!?][\"')\]]*$", chunk)) or right == len(text)
            options.append((right, len(chunk), duration, sentence,
                            bool(re.search(r"[,;:][\"')\]]*$", chunk))))
        soft = [o for o in options if o[1] <= SOFT_CHARS and o[2] <= SOFT_CUE_MS]
        sentences = [o for o in soft if o[3]]
        # Let a nearby sentence end exceed the soft targets modestly instead
        # of producing a tiny sentence cue plus an arbitrary mid-sentence cut.
        nearby = [o for o in options if o[3] and o[1] <= 120]
        if sentences and (sentences[-1][1] >= 40 or not nearby):
            chosen = sentences[-1]
        elif nearby:
            chosen = nearby[0]
        elif soft:
            commas = [o for o in soft if o[4] and o[1] >= 70]
            chosen = commas[-1] if commas else soft[-1]
        else:
            raise ValueError("Cohere cannot split text safely within timing bounds")
        base = chosen[0]
        boundaries.append(base)
    pieces = []
    leading = ""
    for left, right in zip(boundaries, boundaries[1:]):
        chunk = text[left:right]
        matching = [a for a in anchors if a[0] < right and a[1] > left]
        if not matching:
            # An unaligned phrase has no invented timeline: attach its exact
            # text to the neighboring phrase. Never discard missing words.
            if pieces:
                pieces[-1][2] += chunk
            else:
                leading += chunk
            continue
        start = max(low, min(a[2] for a in matching))
        end = min(high, max(a[3] for a in matching))
        pieces.append([start, end, leading + chunk, low, high])
        leading = ""
    return pieces


def sentence_cues(segments, audio_duration=None):
    """Retain every transcript character or reject unusable timing explicitly.

    Merge short neighboring phrases only across <=800ms gaps and within eight
    seconds. Otherwise extend by at most 300ms, inside segment/audio bounds and
    without overlapping another cue. An impossible alignment raises ValueError
    so the caller can retry with Whisper instead of silently losing text.
    """
    audio_end = _number(audio_duration) if audio_duration is not None else None
    cues = [cue for segment in segments for cue in _segment_cues(segment, audio_end)]
    # Preserve transcript order; silently sorting misaligned words/segments can
    # reorder spoken content. Clamp overlap, then resolve short cues losslessly.
    i = 0
    while i < len(cues):
        cue = cues[i]
        previous = cues[i - 1] if i else None
        following = cues[i + 1] if i + 1 < len(cues) else None
        start = max(cue[0], previous[1] if previous else cue[3])
        if cue[1] - start >= MIN_MS:
            cue[0] = start
            if cue[1] - cue[0] > MAX_CUE_MS:
                raise ValueError("Cohere cue exceeds reasonable duration")
            i += 1
            continue
        # Short/overlapped text may merge, but never stretch across long silence.
        if previous and cue[0] - previous[1] <= MAX_GAP_MS and max(previous[1], cue[1]) - previous[0] <= MAX_CUE_MS:
            previous[1] = max(previous[1], cue[1])
            previous[2] = _join_text(previous[2], cue[2])
            del cues[i]
            continue
        if following and following[0] - cue[1] <= MAX_GAP_MS and max(cue[1], following[1]) - cue[0] <= MAX_CUE_MS:
            following[0] = min(cue[0], following[0])
            following[1] = max(cue[1], following[1])
            following[2] = _join_text(cue[2], following[2])
            following[3] = min(cue[3], following[3])
            del cues[i]
            continue
        # A single very short word can borrow <=300ms of its immediate context.
        end_limit = min(cue[4], following[0] if following else cue[4])
        new_end = min(end_limit, max(cue[1], start + MIN_MS))
        new_start = max(cue[3], previous[1] if previous else cue[3], min(start, new_end - MIN_MS))
        if new_end - new_start < MIN_MS or start - new_start > MIN_MS or new_end - cue[1] > MIN_MS:
            raise ValueError("Cohere short cue cannot retain text within timing bounds")
        cue[0], cue[1] = new_start, new_end
        i += 1
    if any(a[1] > b[0] for a, b in zip(cues, cues[1:])):
        raise ValueError("Cohere cue overlap remains")
    if _normalized(_combined_text(c[2] for c in cues)) != _normalized(
        _combined_text(s.get("text", "") for s in segments)
    ):
        raise ValueError("Cohere transcript content/word boundaries changed during grouping")
    return [(start, end, text.strip()) for start, end, text, _, _ in cues]


def timestamp(ms):
    seconds, ms = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{ms:03d}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model")
    parser.add_argument("audio")
    parser.add_argument("output")
    args = parser.parse_args()
    model = Path(args.model)
    if not model.is_dir() or not (model / "config.json").is_file() or not any(model.glob("*.safetensors")):
        parser.error("Cohere model directory must contain config.json and safetensors weights")
    # WAV is the local entry's contract; reject other formats before importing
    # or loading the model, rather than wasting a complete inference first.
    try:
        with wave.open(args.audio) as audio:
            duration = audio.getnframes() / audio.getframerate()
    except (wave.Error, EOFError, OSError) as exc:
        parser.error(f"Cohere English input must be a readable WAV: {exc}")
    from mlx_audio.stt import load

    result = load(str(model)).generate(args.audio, language="en", transcript_mode="verbatim", word_timestamps=True)
    cues = sentence_cues(result.segments, duration)
    if not cues:
        # Deliberate failover even for silence: an empty backend result cannot
        # establish whether speech was missed. Whisper keeps anti-hallucination
        # flags, but silence still needs review (documented tradeoff).
        raise ValueError("Cohere returned no usable timestamped transcript")
    # Check the overall transcript too: segment grouping alone cannot detect
    # text that the backend omitted from its segment list.
    if _normalized(result.text) != _normalized(_combined_text(c[2] for c in cues)):
        raise ValueError("Cohere transcript and timestamped segments disagree")
    Path(args.output).write_text("\n\n".join(
        f"{i}\n{timestamp(start)} --> {timestamp(end)}\n{text}"
        for i, (start, end, text) in enumerate(cues, 1)
    ) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
