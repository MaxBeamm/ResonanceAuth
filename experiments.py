"""Phase 3 experiments for ResonanceAuth.

This script turns the plan in the presentation guide into a repeatable run:

  * take one or more audio clips,
  * register each original with the normal ResonanceAuth pipeline,
  * create benign and meaningful transformations,
  * verify every transformed file with the real signature + similarity pipeline,
  * score the results, sweep the threshold, and write CSV / JSON / Markdown / plots.

It uses the same fingerprints, Merkle tree, Ed25519 signature and cosine score as
core.py. It does not change the application or its database.

Examples (PowerShell):
    python experiments.py --input C:\\clips --out experiment_results\\run1
    python experiments.py --synthetic
    python experiments.py --input clip1.wav clip2.wav --sweep-min 0.8 --sweep-step 0.002

For real results, use a handful of 20-30 second royalty-free/public-domain clips.
The synthetic mode is only a smoke test of this harness.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import librosa  # decoding/resampling of the test corpus
import matplotlib
# "Agg" is a headless backend: it writes PNGs without opening a GUI window.
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import soundfile as sf  # WAV writing and the optional libsndfile MP3 fallback
from scipy import signal  # Butterworth filters used by the EQ transforms

import core  # the real ResonanceAuth fingerprint/signature/verification pipeline

# File types accepted when a directory is passed to --input.
AUDIO_EXTENSIONS = {".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aiff", ".aif"}

# Mirror core.py's processing settings so experiments use the same grid as the app.
RATE = core.RATE                    # sample rate, in Hz
SEGMENT_SECONDS = core.SEGMENT_SECONDS  # fixed segment length, in seconds
SEGMENT_SAMPLES = RATE * SEGMENT_SECONDS  # samples in one whole segment

# Shared MIDI note pool for the synthetic generator. The generator below keeps
# its own local copy, so this is mainly documentation of the intended scale.
SEGMENT_MIDI = [48, 50, 52, 53, 55, 57, 59, 60, 62, 64]


# ---------------------------------------------------------------------------
# Small data holders


@dataclass
class Track:
    """One reference clip loaded into memory.

    ``audio`` is always trimmed to a whole number of segments so that every
    segment boundary used by the experiment matches the boundaries used by
    ``core.py`` when it fingerprints the reference.
    """

    name: str          # slug used in file names and reports
    audio: np.ndarray  # mono float32 samples at core.RATE
    segments: int      # number of complete SEGMENT_SECONDS chunks
    source: str        # original path, or "synthetic"


@dataclass
class Case:
    """One transformed file that will be verified against a registered track.

    ``affected`` holds zero-based reference-segment indexes. For a benign
    transform it is empty; for a replacement it is the single replaced
    segment; for an insertion or deletion it is every segment from the edit
    point onward, because fixed alignment shifts after the edit.
    """

    base: str                       # name of the registered reference track
    name: str                       # short case name, e.g. "mp3_64k"
    category: str                   # benign | replace | insert | delete
    transform: str                  # mp3 | volume | equalizer | replace | ...
    path: Path                      # generated audio file to verify
    ref_segments: int               # segment count of the registered reference
    affected: tuple[int, ...]       # zero-based segments expected to change
    edit_segment: int | None = None  # first segment touched by a meaningful edit
    note: str = ""                  # human-readable transform details
    encoder: str = ""               # "ffmpeg" or "libsndfile" for MP3 cases
    target_kbps: int | None = None  # requested MP3 bitrate
    actual_kbps: float | None = None  # measured file bitrate
    scores: list[float | None] = field(default_factory=list)  # per-segment cosine
    incoming_segments: int | None = None  # segments the verifier actually saw
    error: str | None = None        # set when verification fails


# ---------------------------------------------------------------------------
# Audio helpers


def _normalize_peak(audio: np.ndarray, peak: float = 0.9) -> np.ndarray:
    """Scale a clip so its loudest sample sits at ``peak`` (default 0.9).

    Every generated file is peak-normalized to avoid clipping and to make the
    volume transforms meaningful: the reference is normalized to 0.60, so a
    x0.4 gain really is quieter and a x1.5 gain really is louder.
    """
    audio = np.asarray(audio, dtype=np.float64)
    current = float(np.max(np.abs(audio))) if len(audio) else 0.0
    if current > 1e-12:
        audio = audio * (peak / current)
    return np.clip(audio, -1.0, 1.0).astype(np.float32)


def _fit_length(audio: np.ndarray, length: int) -> np.ndarray:
    """Trim or tile audio to exactly ``length`` samples."""
    if len(audio) >= length:
        return np.asarray(audio[:length], dtype=np.float32)
    if len(audio) == 0:
        return np.zeros(length, dtype=np.float32)
    # Tile short donors so the inserted/replacement segment is always full size.
    repeats = int(math.ceil(length / len(audio)))
    return np.tile(np.asarray(audio, dtype=np.float32), repeats)[:length]


def _write_wav(path: Path, audio: np.ndarray) -> None:
    """Write mono 16-bit PCM WAV at the rate used by core.py."""
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), np.clip(audio, -1.0, 1.0).astype(np.float32),
             RATE, subtype="PCM_16")


def _lowpass(audio: np.ndarray, cutoff: float) -> np.ndarray:
    """Second-order Butterworth low-pass, used to isolate bass energy."""
    sos = signal.butter(2, cutoff, btype="lowpass", fs=RATE, output="sos")
    return signal.sosfilt(sos, audio).astype(np.float32)


def _highpass(audio: np.ndarray, cutoff: float) -> np.ndarray:
    """Second-order Butterworth high-pass, used to isolate treble energy."""
    sos = signal.butter(2, cutoff, btype="highpass", fs=RATE, output="sos")
    return signal.sosfilt(sos, audio).astype(np.float32)


def _load_at_core_rate(path: Path) -> tuple[np.ndarray, int]:
    """Decode any supported file to mono float32 at core.RATE."""
    audio, _ = librosa.load(str(path), sr=RATE, mono=True)
    return np.asarray(audio, dtype=np.float32), RATE


def _slug(text: str) -> str:
    """Turn a filename into a safe lowercase identifier for reports."""
    clean = "".join(c.lower() if c.isalnum() else "_" for c in text).strip("_")
    return clean or "track"


# ---------------------------------------------------------------------------
# Synthetic corpus (smoke-test only)


def _midi_to_hz(note: float) -> float:
    """Convert a MIDI note number to frequency in Hz (A4 = MIDI 69 = 440 Hz)."""
    return 440.0 * (2.0 ** ((note - 69.0) / 12.0))


def _synth_track(seed: int, style: str, seconds: float = 30.0) -> np.ndarray:
    """Build a deterministic, non-repeating synthetic clip with a distinct timbre.

    This exists only so the harness can be smoke-tested without downloading
    real music. The notes, chord progression and noise are seeded, so repeated
    runs with the same seed produce the same audio.
    """
    rng = np.random.default_rng(seed)
    total = int(seconds * RATE)
    out = np.zeros(total, dtype=np.float64)
    chord_seconds = 2.5  # one chord every 2.5 s, i.e. two chords per segment
    chord_count = int(math.ceil(seconds / chord_seconds))
    roots = [48, 50, 52, 53, 55, 57, 59, 60, 62, 64]

    for i in range(chord_count):
        start = int(i * chord_seconds * RATE)
        end = min(int((i + 1) * chord_seconds * RATE), total)
        if start >= total:
            break
        local = np.arange(end - start, dtype=np.float64) / RATE  # seconds in chord
        # Fast attack, slow decay: a plucked/struck envelope.
        env = np.minimum(1.0, local / 0.035) * np.exp(-0.30 * local)
        root = roots[(i * 3 + seed) % len(roots)]

        if style == "piano":
            # Major triad with a few harmonics.
            notes = [root, root + 4, root + 7]
            wave = np.zeros_like(local)
            for note in notes:
                freq = _midi_to_hz(note)
                wave += 0.55 * np.sin(2 * np.pi * freq * local)
                wave += 0.20 * np.sin(2 * np.pi * 2 * freq * local)
                wave += 0.08 * np.sin(2 * np.pi * 3 * freq * local)
        elif style == "bass":
            # Low sawtooth plus a short 55 Hz kick.
            note = root - 12
            freq = _midi_to_hz(note)
            wave = 0.55 * signal.sawtooth(2 * np.pi * freq * local)
            wave += 0.30 * np.sin(2 * np.pi * 2 * freq * local)
            kick = np.exp(-24.0 * local) * np.sin(2 * np.pi * 55.0 * local)
            wave += 0.55 * kick
        elif style == "lead":
            # Faster 0.5 s notes, square wave plus an octave.
            notes = [root + 12, root + 16, root + 19, root + 14]
            sub = 0.5
            steps = np.floor(local / sub).astype(int)
            wave = np.zeros_like(local)
            for step in np.unique(steps):
                idx = steps == step
                freq = _midi_to_hz(notes[step % len(notes)])
                wave[idx] = 0.45 * signal.square(2 * np.pi * freq * local[idx], duty=0.35)
                wave[idx] += 0.25 * np.sin(2 * np.pi * 2 * freq * local[idx])
        else:
            # "foreign": deliberately different material used as the edit donor
            # when no real second clip is available.
            note = root + (12 if seed % 2 else -7)
            freq = _midi_to_hz(note)
            wave = 0.60 * signal.sawtooth(2 * np.pi * freq * local)
            wave += 0.25 * np.sin(2 * np.pi * 1.5 * freq * local)

        out[start:end] += env * wave

    # A little broadband texture makes the clips less ideal than pure tones.
    out += 0.0025 * rng.standard_normal(total)
    return _normalize_peak(out, 0.60)


def _synthetic_tracks(seed: int, count: int = 3) -> list[Track]:
    """Create the built-in three-track smoke-test corpus."""
    styles = ["piano", "bass", "lead"]
    tracks: list[Track] = []
    for i in range(count):
        # Different offsets keep the three tracks distinguishable.
        style = styles[i % len(styles)]
        audio = _synth_track(seed + 101 * i, style, seconds=30.0)
        segments = len(audio) // SEGMENT_SAMPLES
        tracks.append(Track(
            name=f"synthetic_{style}",
            audio=audio[:segments * SEGMENT_SAMPLES],
            segments=segments,
            source="synthetic",
        ))
    return tracks


# ---------------------------------------------------------------------------
# Input corpus


def _collect_audio_files(inputs: list[Path]) -> list[Path]:
    """Expand --input paths into a de-duplicated list of audio files.

    Directories are searched recursively. Duplicate paths are removed by
    resolved location so passing both a directory and one of its files does
    not create the same reference twice.
    """
    files: list[Path] = []
    seen: set[Path] = set()
    for raw in inputs:
        path = raw.expanduser()
        if not path.exists():
            print(f"[warn] input does not exist: {path}")
            continue
        candidates: list[Path]
        if path.is_dir():
            candidates = sorted(p for p in path.rglob("*")
                                if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS)
        elif path.is_file():
            candidates = [path]
        else:
            continue
        for candidate in candidates:
            try:
                key = candidate.resolve()
            except OSError:
                key = candidate
            if key not in seen:
                seen.add(key)
                files.append(candidate)
    return files


def _load_tracks(files: list[Path], limit: int | None,
                 max_seconds: float | None) -> list[Track]:
    """Decode input files and keep only clips long enough to experiment on.

    A clip needs at least two complete 5-second segments: one to replace/delete
    and one to leave untouched, otherwise "localization" has no meaning.
    """
    tracks: list[Track] = []
    used_names: set[str] = set()
    for path in files:
        try:
            audio, _ = _load_at_core_rate(path)
        except Exception as exc:
            print(f"[warn] could not read {path}: {type(exc).__name__}: {exc}")
            continue

        segments = len(audio) // SEGMENT_SAMPLES
        if segments < 2:
            print(f"[warn] skipping {path.name}: need at least two complete "
                  f"{SEGMENT_SECONDS}-second segments")
            continue
        # --max-seconds is rounded down to whole segments; partial segments are
        # never included because core.py ignores them as well.
        if max_seconds is not None:
            segments = min(segments, int(max_seconds // SEGMENT_SECONDS))
        if segments < 2:
            print(f"[warn] skipping {path.name}: --max-seconds leaves fewer than two segments")
            continue

        audio = _normalize_peak(audio[:segments * SEGMENT_SAMPLES], 0.60)
        name = _slug(path.stem)
        # Make names unique so two files called song.wav in different folders
        # do not overwrite each other's generated audio.
        if name in used_names:
            suffix = 2
            while f"{name}_{suffix}" in used_names:
                suffix += 1
            name = f"{name}_{suffix}"
        used_names.add(name)
        tracks.append(Track(name=name, audio=audio, segments=segments,
                            source=str(path)))
        if limit is not None and len(tracks) >= limit:
            break
    return tracks


# ---------------------------------------------------------------------------
# Transform generation


def _encode_mp3(source_wav: Path, destination: Path, kbps: int,
                duration: float) -> tuple[str, float] | None:
    """Encode with ffmpeg for exact bitrate, otherwise use libsndfile.

    libsndfile's MP3 encoder takes a quality/compression level, not a bitrate.
    Its observed mapping is close to bitrate = 160 * (1 - compression_level)
    for these mono 22.05 kHz clips, so the fallback is approximate.
    """
    # Preferred path: ffmpeg supports an exact constant bitrate.
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        command = [
            ffmpeg, "-y", "-loglevel", "error", "-i", str(source_wav),
            "-vn",              # drop any video stream
            "-ac", "1",         # mono, matching the rest of the pipeline
            "-ar", str(RATE),   # resample to core.RATE
            "-codec:a", "libmp3lame", "-b:a", f"{kbps}k", str(destination),
        ]
        result = subprocess.run(command, capture_output=True, text=True)
        if result.returncode == 0 and destination.exists():
            # Estimate the real bitrate from file size and duration.
            actual = destination.stat().st_size * 8.0 / max(duration, 1e-9) / 1000.0
            return "ffmpeg", actual
        print(f"[warn] ffmpeg MP3 encode failed; trying libsndfile "
              f"({result.stderr.strip()[:120]})")

    # Fallback path: libsndfile's encoder exposes quality, not a bitrate.
    if "MP3" not in sf.available_formats():
        print("[warn] this libsndfile build cannot write MP3; skipping MP3 cases")
        return None

    data, samplerate = sf.read(str(source_wav), dtype="float32")
    # Invert the observed approximate mapping bitrate ~= 160 * (1 - quality).
    compression = float(np.clip(1.0 - (kbps / 160.0), 0.01, 0.95))
    try:
        sf.write(
            str(destination), data, samplerate,
            format="MP3", subtype="MPEG_LAYER_III",
            compression_level=compression, bitrate_mode="CONSTANT",
        )
    except Exception as exc:
        print(f"[warn] libsndfile MP3 encode failed: {type(exc).__name__}: {exc}")
        return None
    actual = destination.stat().st_size * 8.0 / max(duration, 1e-9) / 1000.0
    return "libsndfile", actual


def _foreign_clip(track: Track, tracks: list[Track], track_index: int,
                  seed: int) -> tuple[np.ndarray, str]:
    """Pick one 5-second chunk of *different* audio for replace/insert edits.

    Using another real track is the most realistic "meaningful change". If the
    corpus has only one track, a synthetic contrasting clip is used instead.
    """
    others = [t for i, t in enumerate(tracks) if i != track_index]
    if others:
        donor = others[track_index % len(others)]
        # Take the donor's middle segment, falling back to its start if short.
        offset = (donor.segments // 2) * SEGMENT_SAMPLES
        audio = donor.audio[offset:offset + SEGMENT_SAMPLES]
        if len(audio) < SEGMENT_SAMPLES:
            audio = donor.audio[:SEGMENT_SAMPLES]
        return _fit_length(audio, SEGMENT_SAMPLES), f"donor:{donor.name}"
    filler = _synth_track(seed + 9001, "foreign", seconds=SEGMENT_SECONDS)
    return _fit_length(filler, SEGMENT_SAMPLES), "synthetic-filler"


def _build_cases(track: Track, tracks: list[Track], track_index: int,
                 audio_dir: Path, seed: int,
                 mp3_bitrates: list[int]) -> tuple[Path, list[Case]]:
    """Generate the reference WAV and every transformed case for one track.

    Returns the reference path (the file that gets registered) and the list of
    cases (the files that get verified). All audio is written under
    ``audio_dir`` as ``<track>__<case>.wav``/``.mp3``.
    """
    base_audio = track.audio[:track.segments * SEGMENT_SAMPLES].copy()
    ref_path = audio_dir / f"{track.name}__reference.wav"
    _write_wav(ref_path, base_audio)

    cases: list[Case] = []
    duration = len(base_audio) / RATE  # used to estimate MP3 bitrate from size

    # Benign: MP3 at the requested bitrates.
    for kbps in mp3_bitrates:
        destination = audio_dir / f"{track.name}__mp3_{kbps}k.mp3"
        encoded = _encode_mp3(ref_path, destination, kbps, duration)
        if encoded is None:
            continue
        encoder, actual = encoded
        cases.append(Case(
            base=track.name,
            name=f"mp3_{kbps}k",
            category="benign",
            transform="mp3",
            path=destination,
            ref_segments=track.segments,
            affected=(),
            note=f"{encoder}, target {kbps} kbps, measured ~{actual:.1f} kbps",
            encoder=encoder,
            target_kbps=kbps,
            actual_kbps=round(actual, 2),
        ))

    # Benign: volume down and up (the reference has peak 0.60).
    for name, gain in (("volume_down", 0.40), ("volume_up", 1.50)):
        destination = audio_dir / f"{track.name}__{name}.wav"
        _write_wav(destination, base_audio * gain)
        cases.append(Case(
            base=track.name, name=name, category="benign", transform="volume",
            path=destination, ref_segments=track.segments, affected=(),
            note=f"gain x{gain:.1f}",
        ))

    # Benign: bass and treble EQ.
    bass = _normalize_peak(base_audio + 0.80 * _lowpass(base_audio, 200.0), 0.90)
    treble = _normalize_peak(base_audio + 0.50 * _highpass(base_audio, 3000.0), 0.90)
    for name, audio in (("eq_bass_boost", bass), ("eq_treble_boost", treble)):
        destination = audio_dir / f"{track.name}__{name}.wav"
        _write_wav(destination, audio)
        cases.append(Case(
            base=track.name, name=name, category="benign", transform="equalizer",
            path=destination, ref_segments=track.segments, affected=(),
        ))

    # Meaningful edits are placed at a middle segment so at least one segment
    # remains on each side of the edit for multi-segment clips.
    target = max(1, min(track.segments - 1, track.segments // 2))
    foreign, donor_note = _foreign_clip(track, tracks, track_index, seed)
    start = target * SEGMENT_SAMPLES
    end = start + SEGMENT_SAMPLES

    # ---- Replace: swap exactly one segment for unrelated audio. ----
    # Length is unchanged, so the fixed segment grid stays aligned and the
    # edited segment can be localized exactly.
    replaced = base_audio.copy()
    replaced[start:end] = foreign
    destination = audio_dir / f"{track.name}__replace_segment_{target + 1}.wav"
    _write_wav(destination, replaced)
    cases.append(Case(
        base=track.name,
        name=f"replace_segment_{target + 1}",
        category="replace",
        transform="replace",
        path=destination,
        ref_segments=track.segments,
        affected=(target,),  # only this reference segment should score low
        edit_segment=target,
        note=donor_note,
    ))

    # ---- Delete: remove one segment, shortening the recording. ----
    # Everything after the cut now starts one segment earlier, so the fixed
    # grid is misaligned from ``target`` onward; exact localization is not
    # defined for this case type.
    deleted = np.concatenate([base_audio[:start], base_audio[end:]])
    destination = audio_dir / f"{track.name}__delete_segment_{target + 1}.wav"
    _write_wav(destination, deleted)
    cases.append(Case(
        base=track.name,
        name=f"delete_segment_{target + 1}",
        category="delete",
        transform="delete",
        path=destination,
        ref_segments=track.segments,
        affected=tuple(range(target, track.segments)),
        edit_segment=target,
        note=f"{donor_note}; alignment shifts from segment {target + 1} onward",
    ))

    # ---- Insert: add one foreign segment before ``target``. ----
    # This lengthens the recording and shifts later material by one segment,
    # so it is an alignment stress case rather than an exact-localization case.
    inserted = np.concatenate([
        base_audio[:start], foreign, base_audio[start:],
    ])
    destination = audio_dir / f"{track.name}__insert_before_{target + 1}.wav"
    _write_wav(destination, inserted)
    cases.append(Case(
        base=track.name,
        name=f"insert_before_{target + 1}",
        category="insert",
        transform="insert",
        path=destination,
        ref_segments=track.segments,
        affected=tuple(range(target, track.segments)),
        edit_segment=target,
        note=f"{donor_note}; alignment shifts from segment {target + 1} onward",
    ))

    return ref_path, cases


# ---------------------------------------------------------------------------
# Running the real pipeline


def _incoming_segment_count(results: list[dict], ref_segments: int) -> int:
    """Best-effort count of how many segments the verifier actually compared.

    ``core.verify`` returns one entry per reference segment, with ``N/A`` for
    missing audio. If it returns more entries than the reference has, the
    incoming file was longer (an insertion); otherwise count the entries that
    produced a numeric similarity.
    """
    numeric = sum(1 for item in results if item["similarity"] is not None)
    if len(results) > ref_segments:
        return len(results)
    return numeric


def _evaluate_case(case: Case, threshold: float) -> dict:
    """Apply one threshold to one case and derive detection/localization flags.

    A segment is *flagged* when its cosine similarity is below ``threshold`` or
    missing. For benign cases we therefore want no flags; for meaningful edits
    we want flags on exactly the affected segments.
    """
    ref_n = case.ref_segments
    scores = list(case.scores)
    flags = []
    for i in range(ref_n):
        similarity = scores[i] if i < len(scores) else None
        flags.append(similarity is None or similarity < threshold)

    affected = set(case.affected)          # segments that should have changed
    unaffected = set(range(ref_n)) - affected  # segments that should still match
    flagged = [i for i, flag in enumerate(flags) if flag]
    affected_flagged = [
        i for i in sorted(affected)
        if i < len(scores) and scores[i] is not None and scores[i] < threshold
    ]
    # A false alarm is a flag on a segment the transform was not supposed to touch.
    false_alarms = [i for i in flagged if i in unaffected]
    # Insert/delete change the number of segments the verifier sees.
    length_change_seen = (
        case.incoming_segments is not None
        and case.incoming_segments != case.ref_segments
    )

    if case.category == "benign":
        # Benign transforms should be accepted only if nothing was flagged.
        detected = None
        localized = None
        accepted = not flagged
    elif case.category == "replace":
        # Detected if the edited segment was flagged. Localized only when that
        # is the *only* flagged segment (no collateral false alarms).
        detected = bool(affected_flagged)
        localized = set(flagged) == affected
        accepted = None
    else:
        # Insert/delete: alignment shifts, so "exact localization" is undefined.
        # We still record whether any expected-to-change segment was flagged.
        detected = bool(affected_flagged)
        localized = None
        accepted = None

    return {
        "base": case.base,
        "case": case.name,
        "category": case.category,
        "transform": case.transform,
        "path": str(case.path),
        "ref_segments": ref_n,
        "incoming_segments": case.incoming_segments,
        "affected": sorted(affected),
        "unaffected": sorted(unaffected),
        "scores": scores,
        "flagged": flagged,
        "affected_flagged": affected_flagged,
        "false_alarms": false_alarms,
        "detected": detected,
        "localized": localized,
        "accepted": accepted,
        "length_change_seen": length_change_seen,
        "note": case.note,
        "error": case.error,
        "encoder": case.encoder,
        "target_kbps": case.target_kbps,
        "actual_kbps": case.actual_kbps,
    }


def _aggregate(rows: list[dict], threshold: float) -> dict:
    """Combine evaluated cases into the headline metrics for one threshold.

    The rates are computed per case (acceptance/detection) or per segment
    (false alarms), which is why the docstrings/report label the units
    explicitly.
    """
    benign = [r for r in rows if r["category"] == "benign"]
    replace = [r for r in rows if r["category"] == "replace"]
    shifts = [r for r in rows if r["category"] in ("insert", "delete")]
    meaningful = replace + shifts  # all deliberate edits, including alignment shifts

    # False-alarm rate is measured over every segment that should still match.
    unaffected_count = sum(len(r["unaffected"]) for r in rows)
    false_alarm_count = sum(len(r["false_alarms"]) for r in rows)

    # Build one-vs-rest calibration scores:
    #   positive = a segment that was deliberately replaced,
    #   negative = any benign segment or an untouched segment of a replace case.
    # Insert/delete rows are excluded because their alignment shift makes the
    # per-segment ground truth ambiguous.
    positives: list[float] = []
    negatives: list[float] = []
    for row in rows:
        if row["category"] not in ("benign", "replace"):
            continue
        affected = set(row["affected"])
        for i, score in enumerate(row["scores"][:row["ref_segments"]]):
            if score is None:
                continue
            if row["category"] == "replace" and i in affected:
                positives.append(score)
            else:
                negatives.append(score)

    # For calibration, an edited segment is a true positive when it is flagged:
    # flagged means "similarity below threshold". An untouched segment is a
    # true negative when it is accepted.
    tp = sum(1 for score in positives if score < threshold)
    fn = len(positives) - tp
    fp = sum(1 for score in negatives if score < threshold)
    tn = len(negatives) - fp
    total = tp + fn + fp + tn
    tpr = tp / len(positives) if positives else None
    fpr = fp / len(negatives) if negatives else None
    youden = (tpr - fpr) if tpr is not None and fpr is not None else None
    accuracy = ((tp + tn) / total) if total else None

    # Case-level counts used by the acceptance/detection rates below.
    benign_accepted = sum(1 for r in benign if r["accepted"])
    replace_detected = sum(1 for r in replace if r["detected"])
    replace_localized = sum(1 for r in replace if r["localized"])
    shift_detected = sum(1 for r in shifts if r["detected"])
    meaningful_detected = sum(1 for r in meaningful if r["detected"])

    return {
        # Threshold this row was computed at.
        "threshold": threshold,
        # Benign acceptance: a case is accepted only if no segment was flagged.
        "benign_cases": len(benign),
        "benign_accepted": benign_accepted,
        "benign_acceptance_rate": (benign_accepted / len(benign)) if benign else None,
        # In-place replacement: detection and exact localization.
        "replace_cases": len(replace),
        "replace_detected": replace_detected,
        "replace_detection_rate": (replace_detected / len(replace)) if replace else None,
        "replace_localized": replace_localized,
        "localization_accuracy": (replace_localized / len(replace)) if replace else None,
        # Insert/delete: numeric detection only; alignment-aware localization is
        # out of scope for the first version.
        "shift_cases": len(shifts),
        "shift_detected": shift_detected,
        "shift_detection_rate": (shift_detected / len(shifts)) if shifts else None,
        "meaningful_cases": len(meaningful),
        "meaningful_detected": meaningful_detected,
        "meaningful_detection_rate": (meaningful_detected / len(meaningful)) if meaningful else None,
        "length_change_seen": sum(1 for r in shifts if r["length_change_seen"]),
        # Segment-level false alarms over all segments that should have matched.
        "false_alarm_segments": false_alarm_count,
        "unaffected_segments": unaffected_count,
        "false_alarm_rate": (false_alarm_count / unaffected_count) if unaffected_count else None,
        # Confusion matrix for threshold calibration (edited = positive).
        "calibration_positives": len(positives),
        "calibration_negatives": len(negatives),
        "tp": tp,
        "fn": fn,
        "fp": fp,
        "tn": tn,
        "tpr": tpr,
        "fpr": fpr,
        "youden_j": youden,
        "calibration_accuracy": accuracy,
    }


def _sweep(cases: list[Case], start: float, stop: float, step: float,
           default: float) -> list[dict]:
    """Re-evaluate every case at each threshold from ``start`` to ``stop``.

    The default threshold is always included even when it does not land on the
    sweep grid, so the report can compare "default" and "best" directly.
    """
    if step <= 0:
        raise ValueError("--sweep-step must be positive")
    if stop < start:
        raise ValueError("--sweep-max must be greater than or equal to --sweep-min")
    count = int(math.floor((stop - start) / step + 0.5))
    thresholds = [round(start + i * step, 6) for i in range(count + 1)]
    if not any(abs(t - default) < 1e-9 for t in thresholds):
        thresholds.append(default)
    thresholds = sorted(set(thresholds))

    sweep = []
    for threshold in thresholds:
        rows = [_evaluate_case(case, threshold) for case in cases]
        sweep.append(_aggregate(rows, threshold))
    return sweep


def _choose_best(sweep: list[dict], default: float) -> dict:
    """Pick the sweep row with the best Youden J (ties: accuracy, then default).

    Youden J = TPR - FPR balances detecting edits against falsely flagging
    untouched segments. If calibration is impossible (no positives/negatives),
    fall back to the caller's default threshold.
    """
    valid = [row for row in sweep
             if row["tpr"] is not None and row["fpr"] is not None]
    if not valid:
        return next(row for row in sweep if abs(row["threshold"] - default) < 1e-9)
    return max(
        valid,
        key=lambda row: (
            row["youden_j"] if row["youden_j"] is not None else -1.0,
            row["calibration_accuracy"] if row["calibration_accuracy"] is not None else -1.0,
            -abs(row["threshold"] - default),  # prefer the default on exact ties
        ),
    )


# ---------------------------------------------------------------------------
# Output files


def _json_safe(value):
    """Recursively convert NumPy/Path values to JSON-serializable types.

    NaN/Inf become ``None`` because strict JSON has no representation for them.
    """
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return None if not np.isfinite(value) else float(value)
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, Path):
        return str(value)
    return value


def _write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    """Write only ``fields`` in a stable order, with a UTF-8 BOM for Excel."""
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _segment_rows(rows: list[dict], threshold: float) -> list[dict]:
    """Flatten case results into one CSV row per reference segment.

    Segment numbers are 1-based and include start/end times so the CSV can be
    read without knowing the segment length.
    """
    output = []
    for row in rows:
        for i, score in enumerate(row["scores"][:row["ref_segments"]]):
            output.append({
                "base": row["base"],
                "case": row["case"],
                "category": row["category"],
                "transform": row["transform"],
                "segment": i + 1,
                "start_s": i * SEGMENT_SECONDS,
                "end_s": (i + 1) * SEGMENT_SECONDS,
                "similarity": None if score is None else round(float(score), 6),
                "match_default": None if score is None else score >= threshold,
                "flagged_default": score is None or score < threshold,
                "affected": i in set(row["affected"]),
                "false_alarm_default": (i in set(row["unaffected"])
                                        and (score is None or score < threshold)),
            })
    return output


def _case_rows(rows: list[dict]) -> list[dict]:
    """Flatten case results into one CSV row per transformed file.

    Segment index lists are joined with semicolons so they stay in one cell.
    """
    return [{
        "base": row["base"],
        "case": row["case"],
        "category": row["category"],
        "transform": row["transform"],
        "path": row["path"],
        "ref_segments": row["ref_segments"],
        "incoming_segments": row["incoming_segments"],
        "affected": ";".join(str(i + 1) for i in row["affected"]),
        "flagged": ";".join(str(i + 1) for i in row["flagged"]),
        "false_alarms": ";".join(str(i + 1) for i in row["false_alarms"]),
        "detected": row["detected"],
        "localized": row["localized"],
        "accepted": row["accepted"],
        "length_change_seen": row["length_change_seen"],
        "encoder": row["encoder"],
        "target_kbps": row["target_kbps"],
        "actual_kbps": row["actual_kbps"],
        "note": row["note"],
        "error": row["error"],
    } for row in rows]


def _plot_distribution(rows: list[dict], default: float, path: Path) -> None:
    """Scatter every segment score grouped by its role in the experiment.

    This is the clearest view of separability: benign scores should sit high,
    edited scores should sit low, and the default threshold line shows where
    the current cut-off falls.
    """
    groups: list[tuple[str, list[float]]] = []
    # Collect the four groups of scores that matter for interpretation.
    benign = [s for r in rows if r["category"] == "benign"
              for s in r["scores"][:r["ref_segments"]] if s is not None]
    replace_target = [r["scores"][r["affected"][0]] for r in rows
                      if r["category"] == "replace" and r["affected"]
                      and r["scores"][r["affected"][0]] is not None]
    replace_untouched = [
        s for r in rows if r["category"] == "replace"
        for i, s in enumerate(r["scores"][:r["ref_segments"]])
        if s is not None and i in set(r["unaffected"])
    ]
    shift_affected = [
        s for r in rows if r["category"] in ("insert", "delete")
        for i, s in enumerate(r["scores"][:r["ref_segments"]])
        if s is not None and i in set(r["affected"])
    ]

    for label, values in (
        ("benign", benign),
        ("replace: edited", replace_target),
        ("replace: untouched", replace_untouched),
        ("insert/delete: affected", shift_affected),
    ):
        if values:
            groups.append((label, values))

    if not groups:
        return

    fig, ax = plt.subplots(figsize=(9, 4.5))
    # Small deterministic vertical jitter stops identical scores from hiding
    # on top of one another.
    rng = np.random.default_rng(0)
    all_scores = [score for _, values in groups for score in values]
    for y, (label, values) in enumerate(groups):
        xs = np.asarray(values, dtype=float)
        ys = np.full(len(xs), y, dtype=float) + rng.uniform(-0.09, 0.09, len(xs))
        ax.scatter(xs, ys, alpha=0.65, s=28, label=f"{label} (n={len(xs)})")

    ax.axvline(default, color="black", linestyle="--", linewidth=1.2,
               label=f"default tau={default:.3f}")
    ax.set_yticks(range(len(groups)))
    ax.set_yticklabels([label for label, _ in groups])
    ax.set_xlim(min(0.5, min(all_scores) - 0.02), 1.01)
    ax.set_xlabel("Cosine similarity")
    ax.set_title("Similarity by segment role")
    ax.grid(axis="x", alpha=0.25)
    ax.legend(loc="lower left", fontsize=8)
    fig.tight_layout()
    fig.savefig(path, dpi=160)
    plt.close(fig)


def _plot_sweep(sweep: list[dict], default: float, best: float, path: Path) -> None:
    """Plot the threshold trade-off: acceptance, detection, false alarms, localization."""
    thresholds = [row["threshold"] for row in sweep]

    def values(key: str) -> list[float]:
        # None (undefined rate) is plotted as a gap rather than zero.
        return [np.nan if row[key] is None else row[key] for row in sweep]

    fig, ax = plt.subplots(figsize=(9, 4.8))
    ax.plot(thresholds, values("benign_acceptance_rate"),
            label="benign acceptance", linewidth=2)
    ax.plot(thresholds, values("replace_detection_rate"),
            label="in-place replacement detection", linewidth=2)
    ax.plot(thresholds, values("false_alarm_rate"),
            label="false-alarm rate (segments)", linewidth=2)
    ax.plot(thresholds, values("localization_accuracy"),
            label="exact localization (replacements)", linewidth=2)
    ax.axvline(default, color="black", linestyle="--", linewidth=1.2,
               label=f"default tau={default:.3f}")
    ax.axvline(best, color="tab:purple", linestyle=":", linewidth=1.8,
               label=f"best sweep tau={best:.3f}")
    ax.set_xlabel("Threshold tau")
    ax.set_ylabel("Rate")
    ax.set_ylim(-0.02, 1.02)
    ax.grid(alpha=0.25)
    ax.legend(fontsize=8, loc="best")
    ax.set_title("Threshold trade-off")
    fig.tight_layout()
    fig.savefig(path, dpi=160)
    plt.close(fig)


def _plot_heatmap(rows: list[dict], default: float, path: Path) -> None:
    """Draw a case-by-segment heat map of cosine similarity.

    Rows are cases (capped at 40 so labels stay readable), columns are
    reference segments. Missing segments render as blank cells.
    """
    usable = [r for r in rows if r["scores"]]
    if not usable:
        return
    usable = usable[:40]
    max_segments = max(r["ref_segments"] for r in usable)
    # One matrix cell per case/segment; NaN means the verifier had no audio there.
    matrix = np.full((len(usable), max_segments), np.nan, dtype=float)
    for y, row in enumerate(usable):
        for x in range(row["ref_segments"]):
            if x < len(row["scores"]) and row["scores"][x] is not None:
                matrix[y, x] = row["scores"][x]

    fig, ax = plt.subplots(figsize=(max(7, max_segments * 1.15), max(3.5, len(usable) * 0.33)))
    image = ax.imshow(matrix, aspect="auto", cmap="RdYlGn", vmin=0.5, vmax=1.0)
    ax.set_xticks(range(max_segments))
    ax.set_xticklabels(
        [f"{i + 1}\n{i * SEGMENT_SECONDS}-{(i + 1) * SEGMENT_SECONDS}s"
         for i in range(max_segments)],
        fontsize=8,
    )
    ax.set_yticks(range(len(usable)))
    ax.set_yticklabels([f"{r['base']}:{r['case']}" for r in usable], fontsize=7)
    for y, row in enumerate(usable):
        for x in range(row["ref_segments"]):
            value = matrix[y, x]
            text = "N/A" if np.isnan(value) else f"{value:.2f}"
            ax.text(x, y, text, ha="center", va="center", fontsize=7,
                    color="black" if not np.isnan(value) and value > 0.6 else "white")
    fig.colorbar(image, ax=ax, fraction=0.025, pad=0.02, label="cosine similarity")
    ax.set_title(f"Per-segment similarity (default tau={default:.3f}; values below tau are flagged)")
    fig.tight_layout()
    fig.savefig(path, dpi=160)
    plt.close(fig)


def _write_report(path: Path, args: argparse.Namespace, tracks: list[Track],
                  cases: list[Case], default_metrics: dict, best_metrics: dict,
                  sweep: list[dict], environment: dict) -> None:
    """Write ``summary.md``: a human-readable version of the run.

    The report is assembled as a list of Markdown lines and written once, so
    the file is always complete even if a later section fails.
    """
    lines = []

    # ---- Header and run configuration -----------------------------------
    lines.append("# ResonanceAuth Phase 3 experiment report")
    lines.append("")
    lines.append(f"Generated: {datetime.now().isoformat(timespec='seconds')}")
    lines.append("")
    lines.append("## Configuration")
    lines.append("")
    lines.append(f"- Reference settings: `{core.settings()}`")
    lines.append(f"- Default threshold: `{args.threshold:.3f}`")
    lines.append(f"- Sweep: `{args.sweep_min:.3f}` to `{args.sweep_max:.3f}` "
                 f"step `{args.sweep_step:.3f}`")
    lines.append(f"- Tracks: {len(tracks)}")
    lines.append(f"- MP3 bitrates: {', '.join(str(k) for k in args.mp3_bitrates)} kbps")
    lines.append(f"- Plots: {'disabled' if args.no_plots else 'enabled'}")
    lines.append("")
    lines.append("Environment:")
    for key, value in environment.items():
        lines.append(f"- {key}: `{value}`")
    lines.append("")
    # Loud warning so synthetic smoke-test numbers are never mistaken for results.
    if any(t.source == "synthetic" for t in tracks):
        lines.append("> **Warning:** this run includes synthetic audio. Synthetic "
                     "clips exercise the harness but must not be used as evidence "
                     "in the presentation. Re-run with `--input` on real "
                     "royalty-free/public-domain clips.")
        lines.append("")

    # ---- Per-case results at the default threshold ----------------------
    lines.append("## Results at the default threshold")
    lines.append("")
    lines.append("| Case | Type | Ref segs | Incoming | Affected | Flagged | Detected | Localized | Accepted |")
    lines.append("|---|---|---:|---:|---|---|---|---|---|")
    for row in cases:
        if row.error:
            lines.append(f"| {row.base}:{row.name} | {row.category} | "
                         f"{row.ref_segments} | - | - | - | ERROR | - | - |")
            continue
        affected = ", ".join(str(i + 1) for i in row.affected) or "-"
        # Re-evaluate only for this table so it reflects the default threshold.
        evaluated = _evaluate_case(row, args.threshold)
        flagged = ", ".join(str(i + 1) for i in evaluated["flagged"]) or "-"
        detected = "-" if evaluated["detected"] is None else ("yes" if evaluated["detected"] else "no")
        localized = "-" if evaluated["localized"] is None else ("yes" if evaluated["localized"] else "no")
        accepted = "-" if evaluated["accepted"] is None else ("yes" if evaluated["accepted"] else "no")
        lines.append(f"| {row.base}:{row.name} | {row.category} | {row.ref_segments} | "
                     f"{row.incoming_segments} | {affected} | {flagged} | "
                     f"{detected} | {localized} | {accepted} |")
    lines.append("")

    # ---- Aggregate metrics: default threshold vs best sweep threshold ----
    lines.append("## Aggregate metrics")
    lines.append("")
    lines.append("| Metric | Default tau | Best sweep tau |")
    lines.append("|---|---:|---:|")
    for key, label in (
        ("benign_acceptance_rate", "Benign acceptance rate"),
        ("replace_detection_rate", "In-place replacement detection"),
        ("localization_accuracy", "Exact localization (replacements)"),
        ("shift_detection_rate", "Insert/delete numeric detection"),
        ("meaningful_detection_rate", "All meaningful edits detected"),
        ("false_alarm_rate", "Segment false-alarm rate"),
        ("tpr", "Calibration TPR"),
        ("fpr", "Calibration FPR"),
        ("youden_j", "Youden J"),
        ("calibration_accuracy", "Calibration accuracy"),
    ):
        def fmt(value):
            return "n/a" if value is None else f"{value:.3f}"
        lines.append(f"| {label} | {fmt(default_metrics.get(key))} | "
                     f"{fmt(best_metrics.get(key))} |")
    lines.append("")
    lines.append(f"Best threshold selected by Youden J: **{best_metrics['threshold']:.3f}** "
                 f"(default was {args.threshold:.3f}).")
    lines.append("")
    lines.append("The threshold calibration uses benign segments as negatives and "
                 "in-place replacement segments as positives. Insert/delete cases "
                 "are reported separately because fixed segment alignment shifts "
                 "after the edit; their exact localization is not defined without "
                 "re-alignment.")
    lines.append("")

    # ---- Threshold sweep, sampled to keep the Markdown table readable ----
    lines.append("## Threshold sweep")
    lines.append("")
    lines.append("| tau | Benign acceptance | Replace detection | False alarms | Localization | TPR | FPR | J |")
    lines.append("|---:|---:|---:|---:|---:|---:|---:|---:|")

    def fmt(value):
        return "n/a" if value is None else f"{value:.3f}"

    # Show roughly 25 evenly spaced rows; the complete sweep stays in sweep.csv.
    step = max(1, len(sweep) // 25)
    sampled = sweep[::step]
    best_threshold = best_metrics["threshold"]
    # Always include the selected best threshold, even if sampling skipped it.
    if not any(abs(row["threshold"] - best_threshold) < 1e-9 for row in sampled):
        sampled = sorted(sampled + [best_metrics], key=lambda row: row["threshold"])
    for row in sampled:
        marker = " **best**" if abs(row["threshold"] - best_threshold) < 1e-9 else ""
        lines.append(f"| {row['threshold']:.3f}{marker} | "
                     f"{fmt(row['benign_acceptance_rate'])} | "
                     f"{fmt(row['replace_detection_rate'])} | "
                     f"{fmt(row['false_alarm_rate'])} | "
                     f"{fmt(row['localization_accuracy'])} | "
                     f"{fmt(row['tpr'])} | {fmt(row['fpr'])} | "
                     f"{fmt(row['youden_j'])} |")
    lines.append("")
    # ---- Where the raw data lives, and how to read the numbers -----------
    lines.append("## Files")
    lines.append("")
    lines.append("- `cases.csv`: one row per transformed file")
    lines.append("- `segments.csv`: one row per reference segment per case")
    lines.append("- `sweep.csv`: complete threshold sweep")
    lines.append("- `summary.json`: machine-readable summary")
    lines.append("- `plots/`: similarity distribution, threshold trade-off, case heatmap")
    lines.append("- `audio/`: generated reference and transformed files")
    lines.append("")
    lines.append("## Interpretation notes")
    lines.append("")
    lines.append("- Similarity is cosine similarity; it is not an authentication probability.")
    lines.append("- A missing segment is reported by `core.verify` as `N/A` and is counted as flagged.")
    lines.append("- Insertions and deletions are expected to break the fixed alignment. "
                 "A high segment score after the edit point is a limitation of the "
                 "current first version, not evidence that the edit was harmless.")
    lines.append("- Run the experiment on real royalty-free clips before quoting "
                 "acceptance, detection, false-alarm or localization numbers.")
    lines.append("")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Main


def _environment() -> dict:
    """Record library versions so a run can be reproduced or audited later."""
    import cryptography
    import matplotlib as mpl
    import scipy
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "numpy": np.__version__,
        "librosa": librosa.__version__,
        "soundfile": sf.__version__,
        "scipy": scipy.__version__,
        "matplotlib": mpl.__version__,
        "cryptography": cryptography.__version__,
        "ffmpeg": shutil.which("ffmpeg") or "not found (libsndfile MP3 fallback)",
        "feature_version": core.FEATURE_VERSION,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run ResonanceAuth Phase 3 transformations and threshold experiments.",
    )
    # -- Corpus selection --
    parser.add_argument("--input", "-i", nargs="+", type=Path, default=[],
                        help="audio files or directories with the test corpus")
    parser.add_argument("--synthetic", action="store_true",
                        help="add the built-in synthetic clips (smoke test only)")
    parser.add_argument("--limit", type=int, default=None,
                        help="maximum number of input tracks")
    parser.add_argument("--max-seconds", type=float, default=None,
                        help="trim each track to whole segments up to this duration")
    # -- Output and threshold settings --
    parser.add_argument("--out", "-o", type=Path, default=None,
                        help="output directory (must be new or empty)")
    parser.add_argument("--threshold", type=float, default=0.90,
                        help="default cosine threshold (default: 0.90)")
    parser.add_argument("--sweep-min", type=float, default=0.50)
    parser.add_argument("--sweep-max", type=float, default=1.00)
    parser.add_argument("--sweep-step", type=float, default=0.005)
    parser.add_argument("--no-plots", action="store_true")
    # -- Transform settings and reproducibility --
    parser.add_argument("--mp3-bitrates", type=int, nargs="+", default=[128, 64],
                        help="MP3 target bitrates in kbps (default: 128 64)")
    parser.add_argument("--seed", type=int, default=2026)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the full Phase 3 experiment and return a process exit code."""
    args = _parse_args(argv)
    # With no corpus specified, fall back to synthetic audio so a new user can
    # confirm the harness works. Real experiments should always use --input.
    if not args.input and not args.synthetic:
        print("[info] no --input supplied; using the synthetic smoke-test corpus")
        args.synthetic = True

    # ---- Validate arguments before doing any expensive audio work ----
    if args.limit is not None and args.limit < 1:
        raise SystemExit("--limit must be at least 1")
    if not (-1.0 <= args.threshold <= 1.0):
        raise SystemExit("--threshold must be between -1 and 1")
    if args.sweep_step <= 0:
        raise SystemExit("--sweep-step must be positive")
    if args.sweep_max < args.sweep_min:
        raise SystemExit("--sweep-max must be greater than or equal to --sweep-min")
    if any(k <= 0 for k in args.mp3_bitrates):
        raise SystemExit("--mp3-bitrates values must be positive")

    # ---- Build the list of reference tracks -----------------------------
    tracks: list[Track] = []
    files = _collect_audio_files(args.input)
    if files:
        tracks.extend(_load_tracks(files, args.limit, args.max_seconds))

    # Synthetic tracks are appended after real ones and only when requested.
    if args.synthetic:
        synthetic = _synthetic_tracks(args.seed)
        used = {track.name for track in tracks}
        for track in synthetic:
            # De-duplicate names against any real tracks already loaded.
            name = track.name
            suffix = 2
            while name in used:
                name = f"{track.name}_{suffix}"
                suffix += 1
            track.name = name
            used.add(name)
            if args.max_seconds is not None:
                max_segments = int(args.max_seconds // SEGMENT_SECONDS)
                if max_segments < 2:
                    continue
                track.segments = min(track.segments, max_segments)
                track.audio = track.audio[:track.segments * SEGMENT_SAMPLES]
            if args.limit is not None and len(tracks) >= args.limit:
                break
            tracks.append(track)

    if not tracks:
        print("[error] no usable tracks (each track needs at least two 5-second segments)")
        return 1

    # ---- Create an isolated output directory ----------------------------
    # Each run gets its own SQLite database, so registrations from previous
    # experiments never leak into this one.
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = args.out if args.out is not None else Path("experiment_results") / f"run_{timestamp}"
    if run_dir.exists() and any(run_dir.iterdir()):
        raise SystemExit(f"Output directory is not empty: {run_dir}\n"
                         "Choose a new --out path or remove the existing directory.")
    run_dir.mkdir(parents=True, exist_ok=True)
    audio_dir = run_dir / "audio"
    plots_dir = run_dir / "plots"
    audio_dir.mkdir(parents=True, exist_ok=True)
    if not args.no_plots:
        plots_dir.mkdir(parents=True, exist_ok=True)

    db_path = run_dir / "references.sqlite3"
    core.init_db(db_path)

    # ---- Register each reference and verify all of its transformed cases --
    all_cases: list[Case] = []
    for index, track in enumerate(tracks, start=1):
        print(f"[{index}/{len(tracks)}] {track.name}: {track.segments} segments")
        try:
            # 1. Write the reference and generate every transformed file.
            ref_path, cases = _build_cases(
                track, tracks, index - 1, audio_dir, args.seed + index,
                args.mp3_bitrates,
            )
            # 2. Register through the real app pipeline: fingerprints, Merkle
            #    root, Ed25519 signature and database insert.
            record_id, segment_count = core.register(db_path, track.name, ref_path)
        except Exception as exc:
            print(f"[warn] skipping {track.name}: {type(exc).__name__}: {exc}")
            continue

        # 3. Verify every transformed file and cache its per-segment scores.
        #    The registered segment count is authoritative; generated cases
        #    use the same segmentation but this keeps them in sync.
        for case in cases:
            case.ref_segments = segment_count
            try:
                results = core.verify(db_path, record_id, case.path, args.threshold)
                case.scores = [item["similarity"] for item in results]
                case.incoming_segments = _incoming_segment_count(results, segment_count)
            except Exception as exc:
                case.error = f"{type(exc).__name__}: {exc}"
                print(f"[warn] {track.name}:{case.name}: {case.error}")
        all_cases.extend(cases)

    # Failed verifications are already reported; keep them out of the metrics.
    all_cases = [case for case in all_cases if case.error is None]
    if not all_cases:
        print("[error] no cases were completed successfully")
        return 1

    # ---- Score at the default threshold, then sweep all thresholds -------
    default_rows = [_evaluate_case(case, args.threshold) for case in all_cases]
    default_metrics = _aggregate(default_rows, args.threshold)
    sweep = _sweep(all_cases, args.sweep_min, args.sweep_max,
                   args.sweep_step, args.threshold)
    best_metrics = _choose_best(sweep, args.threshold)
    # Heatmap uses the best threshold so its flags match the reported best row.
    best_rows = [_evaluate_case(case, best_metrics["threshold"]) for case in all_cases]

    # ---- Assemble and write the machine-readable summary -----------------
    environment = _environment()
    summary = {
        "generated": datetime.now().isoformat(timespec="seconds"),
        "configuration": {
            "threshold": args.threshold,
            "sweep_min": args.sweep_min,
            "sweep_max": args.sweep_max,
            "sweep_step": args.sweep_step,
            "mp3_bitrates": args.mp3_bitrates,
            "seed": args.seed,
            "synthetic": args.synthetic,
            "inputs": [str(p) for p in args.input],
            "reference_settings": core.settings(),
        },
        "environment": environment,
        "tracks": [
            {"name": t.name, "segments": t.segments, "source": t.source}
            for t in tracks
        ],
        "default": default_metrics,
        "best": best_metrics,
        "sweep": sweep,
        "cases": [
            {
                "base": row["base"],
                "case": row["case"],
                "category": row["category"],
                "transform": row["transform"],
                "path": row["path"],
                "ref_segments": row["ref_segments"],
                "incoming_segments": row["incoming_segments"],
                "affected": row["affected"],
                "scores": row["scores"],
                "flagged": row["flagged"],
                "false_alarms": row["false_alarms"],
                "detected": row["detected"],
                "localized": row["localized"],
                "accepted": row["accepted"],
                "length_change_seen": row["length_change_seen"],
                "note": row["note"],
                "encoder": row["encoder"],
                "target_kbps": row["target_kbps"],
                "actual_kbps": row["actual_kbps"],
            }
            for row in default_rows
        ],
    }
    # summary.json contains the complete sweep and every case score.
    (run_dir / "summary.json").write_text(
        json.dumps(_json_safe(summary), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    # ---- Write the tabular outputs ---------------------------------------
    # cases.csv: one row per transformed file at the default threshold.
    _write_csv(
        run_dir / "cases.csv",
        _case_rows(default_rows),
        ["base", "case", "category", "transform", "path", "ref_segments",
         "incoming_segments", "affected", "flagged", "false_alarms",
         "detected", "localized", "accepted", "length_change_seen",
         "encoder", "target_kbps", "actual_kbps", "note", "error"],
    )
    # segments.csv: one row per reference segment per case.
    _write_csv(
        run_dir / "segments.csv",
        _segment_rows(default_rows, args.threshold),
        ["base", "case", "category", "transform", "segment", "start_s", "end_s",
         "similarity", "match_default", "flagged_default", "affected",
         "false_alarm_default"],
    )
    # sweep.csv: one row per threshold, including the full calibration matrix.
    _write_csv(
        run_dir / "sweep.csv",
        sweep,
        ["threshold", "benign_cases", "benign_accepted", "benign_acceptance_rate",
         "replace_cases", "replace_detected", "replace_detection_rate",
         "replace_localized", "localization_accuracy", "shift_cases",
         "shift_detected", "shift_detection_rate", "meaningful_cases",
         "meaningful_detected", "meaningful_detection_rate", "length_change_seen",
         "false_alarm_segments", "unaffected_segments", "false_alarm_rate",
         "calibration_positives", "calibration_negatives", "tp", "fn", "fp", "tn",
         "tpr", "fpr", "youden_j", "calibration_accuracy"],
    )

    # Human-readable Markdown report built from the same numbers.
    _write_report(run_dir / "summary.md", args, tracks, all_cases,
                  default_metrics, best_metrics, sweep, environment)

    # ---- Plots are optional so headless/quick runs stay fast -------------
    if not args.no_plots:
        _plot_distribution(default_rows, args.threshold,
                           plots_dir / "similarity_distribution.png")
        _plot_sweep(sweep, args.threshold, best_metrics["threshold"],
                    plots_dir / "threshold_sweep.png")
        _plot_heatmap(best_rows, best_metrics["threshold"],
                      plots_dir / "case_heatmap.png")

    # ---- Final console summary -------------------------------------------
    print("")
    print(f"Default tau={args.threshold:.3f}:")
    for key in ("benign_acceptance_rate", "replace_detection_rate",
                "localization_accuracy", "false_alarm_rate",
                "meaningful_detection_rate"):
        value = default_metrics.get(key)
        print(f"  {key}: {'n/a' if value is None else f'{value:.3f}'}")
    print(f"Best sweep tau={best_metrics['threshold']:.3f} "
          f"(Youden J={best_metrics.get('youden_j')})")
    print(f"Output: {run_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
