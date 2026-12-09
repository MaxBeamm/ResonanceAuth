from contextlib import closing
"""ResonanceAuth final-report experiments.

Run on REAL recordings:
  python experiments.py --input "C:\\clips" --out experiment_results\\run1

The program does not use the user's normal ResonanceAuth database or keys.
Results on real audio must be gathered before claiming any accuracy numbers.
"""
import argparse
import copy
import csv
import json
import shutil
import sqlite3
import subprocess
import tempfile
from pathlib import Path

import librosa
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import soundfile as sf
from scipy.signal import butter, sosfilt

import core
from artist_keys import create_artist_key, trust_artist

SEGMENT = core.RATE * core.SEGMENT_SECONDS
AUDIO_EXT = {'.wav', '.mp3', '.flac', '.ogg', '.m4a', '.aiff'}
BENIGN = ['original', 'mp3_128k', 'mp3_64k', 'volume_up',
          'volume_down', 'bass_boost', 'treble_boost']
EDITS = ['replace', 'insert', 'delete']


def get_inputs(paths, limit):
    files = []
    for value in paths:
        path = Path(value)
        if path.is_dir():
            files.extend(p for p in sorted(path.rglob('*'))
                         if p.suffix.lower() in AUDIO_EXT)
        elif path.is_file():
            files.append(path)
        else:
            raise ValueError(f'Input does not exist: {path}')
    files = list(dict.fromkeys(p.resolve() for p in files))
    if limit:
        files = files[:limit]
    if not files:
        raise ValueError('No audio files found.')
    return files


def load_clip(path, max_seconds):
    audio, _ = librosa.load(str(path), sr=core.RATE, mono=True)
    max_segments = max_seconds // core.SEGMENT_SECONDS
    count = min(len(audio) // SEGMENT, max_segments)
    if count < 4:
        raise ValueError('Need at least four complete five-second segments.')
    return audio[:count * SEGMENT].astype(np.float32)


def save_wav(path, audio):
    # FLOAT avoids clipping a deliberately amplified test recording.
    sf.write(str(path), audio, core.RATE, subtype='FLOAT')


def make_noise_segment(rng):
    # Replacement material intentionally differs from a music segment.
    noise = rng.normal(0, 0.3, SEGMENT).astype(np.float32)
    sos = butter(3, 3500, fs=core.RATE, output='sos', btype='lowpass')
    return sosfilt(sos, noise).astype(np.float32)


def create_cases(audio, folder, rng):
    """Return name -> (file path, edit index or None, category)."""
    folder.mkdir(parents=True)
    count = len(audio) // SEGMENT
    middle = count // 2
    cases = {}
    def add(name, data, category, edit=None):
        path = folder / f'{name}.wav'
        save_wav(path, data)
        cases[name] = (path, category, edit)

    add('original', audio, 'benign')
    add('volume_up', audio * 1.5, 'benign')
    add('volume_down', audio * 0.5, 'benign')
    bass = butter(2, 250, fs=core.RATE, btype='lowpass', output='sos')
    treble = butter(2, 2500, fs=core.RATE, btype='highpass', output='sos')
    add('bass_boost', audio + 0.5 * sosfilt(bass, audio), 'benign')
    add('treble_boost', audio + 0.5 * sosfilt(treble, audio), 'benign')

    noise = make_noise_segment(rng)
    replaced = audio.copy()
    replaced[middle * SEGMENT:(middle + 1) * SEGMENT] = noise
    add('replace', replaced, 'edit', middle)
    add('insert', np.concatenate((audio[:middle * SEGMENT], noise,
                                  audio[middle * SEGMENT:])), 'edit', middle)
    add('delete', np.concatenate((audio[:middle * SEGMENT],
                                  audio[(middle + 1) * SEGMENT:])), 'edit', middle)
    return cases


def encode_mp3(wav, kbps, output):
    if not shutil.which('ffmpeg'):
        return False
    result = subprocess.run(
        ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y',
         '-i', str(wav), '-codec:a', 'libmp3lame',
         '-b:a', f'{kbps}k', str(output)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f'MP3 encoding failed: {result.stderr.strip()}')
    return True


def run_audio_case(db, record_id, name, path, category, edit, threshold, track):
    rows = core.verify(db, record_id, path, threshold=threshold,
                       trusted_keys_path=db.parent / 'trusted.json')
    scores = [r['similarity'] for r in rows if r['similarity'] is not None]
    flagged = {i for i, row in enumerate(rows) if not row['match']}
    reference_count = len(core.fingerprints(track))
    candidate_count = len(core.fingerprints(path))
    if category == 'benign':
        accepted = candidate_count == reference_count and not flagged
        detected = None
        localized = None
    else:
        accepted = None
        # Length alone detects an insertion or deletion. It does not localize it.
        detected = candidate_count != reference_count or bool(flagged)
        localized = (flagged == {edit}) if name == 'replace' else None

    summary = {
        'case': name, 'category': category, 'status': 'ok',
        'mean_similarity': float(np.mean(scores)) if scores else None,
        'accepted': accepted, 'detected': detected, 'localized': localized,
        'reference_segments': reference_count,
        'candidate_segments': candidate_count,
        'edit_index': edit, 'flagged_segments': sorted(i + 1 for i in flagged),
    }
    segments = [{
        'case': name, 'segment': row['segment'],
        'similarity': row['similarity'], 'flagged': not row['match'],
        'is_replaced_target': name == 'replace' and i == edit,
    } for i, row in enumerate(rows)]
    return summary, segments


def threshold_table(segment_rows, start, stop, step):
    # Benign segments are negatives; intentionally replaced segments positives.
    negatives = [r['similarity'] for r in segment_rows
                 if r['category'] == 'benign'
                 and r['similarity'] is not None]
    positives = [r['similarity'] for r in segment_rows
                 if r['case'] == 'replace' and r['is_replaced_target']
                 and r['similarity'] is not None]
    if not negatives or not positives:
        return [], None

    thresholds = np.arange(start, stop + step * 0.5, step)
    table = []
    for t in thresholds:
        tp = sum(s < t for s in positives)
        fp = sum(s < t for s in negatives)
        tpr = tp / len(positives)
        fpr = fp / len(negatives)
        table.append({
            'threshold': round(float(t), 6),
            'tp': tp, 'fn': len(positives) - tp,
            'fp': fp, 'tn': len(negatives) - fp,
            'tpr': tpr, 'fpr': fpr, 'youden_j': tpr - fpr,
        })
    # When tied, prefer fewer false positives and then the lower threshold.
    best = max(table, key=lambda r: (r['youden_j'], -r['fpr'], -r['threshold']))
    return table, best


def crypto_checks(workdir, db, record_id, original, private_key, public_file, password):
    """Test actual signature, trust, and Merkle-proof code paths."""
    trusted = workdir / 'trusted.json'
    checks = {}
    # The registered record must be rejected before the key is trusted.
    try:
        core.verify(db, record_id, original, trusted_keys_path=trusted)
        checks['untrusted_key_rejected'] = False
    except ValueError as exc:
        checks['untrusted_key_rejected'] = 'UNTRUSTED' in str(exc)

    trust_artist(public_file, trusted)
    try:
        core.verify(db, record_id, original, trusted_keys_path=trusted)
        checks['trusted_signature_accepted'] = True
    except Exception:
        checks['trusted_signature_accepted'] = False

    second_id, _ = core.register(db, 'second signed recording', original,
                                  key_file=private_key, password=password)
    with closing(sqlite3.connect(db)) as conn, conn:
        keys = [row[0] for row in conn.execute(
            'SELECT public_key FROM recordings WHERE id IN (?, ?) ORDER BY id',
            (record_id, second_id))]
    checks['same_persistent_key'] = len(keys) == 2 and keys[0] == keys[1]

    bundle = core.export_segment_proof(db, record_id, 1)
    checks['valid_merkle_proof'] = core.verify_segment_proof(
        bundle, trusted_keys_path=trusted)
    altered = copy.deepcopy(bundle)
    altered['fingerprint'][0] += 100.0
    checks['changed_fingerprint_rejected'] = not core.verify_segment_proof(
        altered, trusted_keys_path=trusted)
    altered = copy.deepcopy(bundle)
    if altered['siblings']:
        altered['siblings'][0] = '00' * 32
        checks['changed_sibling_rejected'] = not core.verify_segment_proof(
            altered, trusted_keys_path=trusted)
    else:
        checks['changed_sibling_rejected'] = None

    # Change the database copy, test, then restore the original contents.
    with closing(sqlite3.connect(db)) as conn, conn:
        old = conn.execute('SELECT fingerprints FROM recordings WHERE id=?',
                           (record_id,)).fetchone()[0]
        vectors = json.loads(old)
        vectors[0][0] += 100.0
        try:
            conn.execute('UPDATE recordings SET fingerprints=? WHERE id=?',
                         (json.dumps(vectors), record_id))
            conn.commit()
            try:
                core.verify(db, record_id, original, trusted_keys_path=trusted)
                checks['changed_reference_rejected'] = False
            except Exception as exc:
                from cryptography.exceptions import InvalidSignature
                checks['changed_reference_rejected'] = isinstance(exc, InvalidSignature)
        finally:
            conn.execute('UPDATE recordings SET fingerprints=? WHERE id=?',
                         (old, record_id))
            conn.commit()

    # Different legitimate key, not present in the trust list.
    other_private = workdir / 'untrusted.pem'
    create_artist_key('Untrusted Test Artist', other_private, password)
    other_id, _ = core.register(db, 'untrusted song', original,
                                key_file=other_private, password=password)
    try:
        core.verify(db, other_id, original, trusted_keys_path=trusted)
        checks['different_key_rejected'] = False
    except ValueError as exc:
        checks['different_key_rejected'] = 'UNTRUSTED' in str(exc)
    return checks


def save_csv(path, rows, columns):
    with path.open('w', newline='', encoding='utf-8') as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def percent(n, d):
    return None if not d else 100 * n / d


def aggregate(cases, name, field):
    items = [r for r in cases if r['case'] == name and r['status'] == 'ok']
    rate = percent(sum(r[field] is True for r in items), len(items))
    similarities = [r['mean_similarity'] for r in items
                    if r['mean_similarity'] is not None]
    mean = float(np.mean(similarities)) if similarities else None
    return {'trials': len(items), 'rate_percent': rate, 'mean_similarity': mean}


def render_markdown(summary):
    def fmt(x, digits=2):
        return 'N/A' if x is None else f'{x:.{digits}f}'
    lines = [
        '# ResonanceAuth — Report Experiment Results',
        '',
        f"Input dataset: **{summary['dataset']}**",
        f"Tracks analyzed: **{summary['tracks']}**",
        f"Default threshold: **{summary['threshold']}**",
        '',
        '## Experiment 1: Benign audio',
        '| Transformation | Tested | Acceptance rate | Mean similarity |',
        '|---|---:|---:|---:|',
    ]
    for name, value in summary['benign'].items():
        lines.append(f"| {name} | {value['trials']} | "
                     f"{fmt(value['rate_percent'])}% | {fmt(value['mean_similarity'], 4)} |")
    lines += ['', '## Experiment 2: Audio edits',
              '| Modification | Tested | Detection rate | Exact localization |',
              '|---|---:|---:|---:|']
    for name, value in summary['edits'].items():
        localization = ('Not measured (fixed alignment)' if name != 'replace'
                        else fmt(value['localization_percent']) + '%')
        lines.append(f"| {name} | {value['trials']} | "
                     f"{fmt(value['detection_percent'])}% | {localization} |")
    lines += ['', '## Experiment 3: Threshold calibration',
              f"Best threshold: **{fmt(summary['best_threshold'], 4)}**",
              f"TPR: **{fmt(summary['tpr'], 4)}**",
              f"FPR: **{fmt(summary['fpr'], 4)}**",
              f"Youden J: **{fmt(summary['youden_j'], 4)}**",
              f"Unchanged-segment false alarm rate at default threshold: "
              f"**{fmt(summary['false_alarm_rate_percent'])}%**",
              '',
              'The threshold above was selected on the same clips used to',
              'measure it. Test on held-out songs before claiming generalization.',
              '',
              '## Experiment 4: Cryptographic checks',
              '| Check | Observed outcome |', '|---|---|']
    for label, ok in summary['crypto'].items():
        label = label.replace('_', ' ')
        status = 'PASS' if ok is True else 'FAIL' if ok is False else 'NOT TESTED'
        lines.append(f'| {label} | {status} |')
    lines += ['', '## Limitations and missing data',
              '- MP3 cases require FFmpeg; missing variants are not counted as passing.',
              '- Insert/delete detection may rely only on length changes. Exact',
              '  localization is not claimed without sequence alignment.',
              '- The noise replacement tests modification detection, not',
              '  general ability to recognize every altered musical passage.',
              '- Artist keys are test identities. Trust means manually pinned',
              '  public keys, not real-world identity verification.',
              '- The project normalizes amplitude, which affects volume tests.',
              '- Only runs on real recordings should be cited as performance evidence.',
              '']
    for failure in summary['errors']:
        lines.append(f"- Unavailable/failed case: {failure}")
    return '\n'.join(lines) + '\n'


def make_plot(table, output):
    if not table:
        return
    x = [row['threshold'] for row in table]
    fig, ax = plt.subplots(figsize=(7, 4))
    ax.plot(x, [row['tpr'] for row in table], label='TPR (replaced segments)')
    ax.plot(x, [row['fpr'] for row in table], label='FPR (benign segments)')
    ax.set(xlabel='Cosine similarity threshold', ylabel='Rate',
           title='ResonanceAuth threshold calibration', ylim=(0, 1.05))
    ax.legend()
    fig.tight_layout()
    fig.savefig(output, dpi=150)
    plt.close(fig)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', '-i', nargs='+', required=True,
                        help='Real audio files or folders (4+ five-second segments each)')
    parser.add_argument('--out', '-o', type=Path, required=True,
                        help='Fresh output folder for report data')
    parser.add_argument('--threshold', type=float, default=0.90)
    parser.add_argument('--sweep-min', type=float, default=0.50)
    parser.add_argument('--sweep-max', type=float, default=1.00)
    parser.add_argument('--sweep-step', type=float, default=0.01)
    parser.add_argument('--max-seconds', type=int, default=30)
    parser.add_argument('--limit', type=int, default=0)
    parser.add_argument('--no-plots', action='store_true')
    return parser.parse_args()


def main():
    args = parse_args()
    if not -1 <= args.threshold <= 1:
        raise SystemExit('Threshold must be in [-1, 1].')
    if not -1 <= args.sweep_min < args.sweep_max <= 1 or args.sweep_step <= 0:
        raise SystemExit('Invalid threshold sweep.')
    if args.max_seconds < 20:
        raise SystemExit('--max-seconds must be at least 20.')
    if args.out.exists() and any(args.out.iterdir()):
        raise SystemExit('Output folder must be new or empty.')
    files = get_inputs(args.input, args.limit)
    args.out.mkdir(parents=True, exist_ok=True)

    all_cases, all_segments, errors = [], [], []
    crypto = {}
    rng = np.random.default_rng(628)
    with tempfile.TemporaryDirectory(prefix='resonance_exp_') as temporary:
        workdir = Path(temporary)
        db = workdir / 'experiment.sqlite3'
        core.init_db(db)
        password = 'temporary-experiment-password'
        private_key = workdir / 'test_artist.pem'
        public_file = create_artist_key('Test Artist (experiment only)',
                                         private_key, password)
        trust_artist(public_file, workdir / 'trusted.json')
        crypto_done = False
        good_tracks = 0

        for number, source in enumerate(files, 1):
            print(f'[{number}/{len(files)}] {source.name}', flush=True)
            try:
                audio = load_clip(source, args.max_seconds)
            except Exception as exc:
                errors.append(f'{source.name}: {exc}')
                continue
            good_tracks += 1
            folder = args.out / 'audio' / f'track_{number:03d}'
            cases = create_cases(audio, folder, rng)
            original = cases['original'][0]
            record_id, _ = core.register(db, source.stem, original,
                                          key_file=private_key, password=password)
            if not crypto_done:
                # A separate untrusted list is used for the test.
                (workdir / 'trusted.json').unlink()
                crypto = crypto_checks(workdir, db, record_id, original,
                                       private_key, public_file, password)
                crypto_done = True

            for kbps in (128, 64):
                mp3_path = folder / f'mp3_{kbps}k.mp3'
                try:
                    if encode_mp3(original, kbps, mp3_path):
                        cases[f'mp3_{kbps}k'] = (mp3_path, 'benign', None)
                    else:
                        errors.append(f'{source.name}: MP3 {kbps}k unavailable (FFmpeg missing)')
                except Exception as exc:
                    errors.append(f'{source.name}: MP3 {kbps}k failed: {exc}')

            for name, (path, category, edit) in cases.items():
                try:
                    result, segments = run_audio_case(
                        db, record_id, name, path, category, edit,
                        args.threshold, original)
                    result['track'] = source.name
                    all_cases.append(result)
                    all_segments.extend({
                        **segment, 'track': source.name, 'category': category
                    } for segment in segments)
                except Exception as exc:
                    errors.append(f'{source.name}/{name}: {exc}')
                    all_cases.append({'track': source.name, 'case': name,
                                      'category': category, 'status': 'error',
                                      'error': str(exc)})
    if good_tracks == 0:
        raise SystemExit('No usable recordings (need >= 20 seconds each).')

    benign = {name: aggregate(all_cases, name, 'accepted') for name in BENIGN}
    edits = {}
    for name in EDITS:
        rows = [r for r in all_cases
                if r['case'] == name and r['status'] == 'ok']
        edits[name] = {
            'trials': len(rows),
            'detection_percent': percent(sum(r['detected'] is True for r in rows), len(rows)),
            'localization_percent': (percent(
                sum(r['localized'] is True for r in rows), len(rows))
                if name == 'replace' else None),
        }

    table, best = threshold_table(all_segments, args.sweep_min,
                                  args.sweep_max, args.sweep_step)
    # False alarms are measured only on benign segment comparisons.
    negatives = [r for r in all_segments
                 if r['category'] == 'benign' and r['similarity'] is not None]
    false_alarm = percent(sum(r['similarity'] < args.threshold for r in negatives),
                          len(negatives))
    summary = {
        'dataset': 'real provided audio (not synthetic)',
        'tracks': good_tracks, 'threshold': args.threshold,
        'benign': benign, 'edits': edits,
        'best_threshold': best['threshold'] if best else None,
        'tpr': best['tpr'] if best else None,
        'fpr': best['fpr'] if best else None,
        'youden_j': best['youden_j'] if best else None,
        'false_alarm_rate_percent': false_alarm,
        'crypto': crypto, 'errors': errors,
        'notes': 'No independent test set used for threshold calibration.'
    }
    (args.out / 'summary.json').write_text(
        json.dumps(summary, indent=2) + '\n', encoding='utf-8')
    (args.out / 'summary.md').write_text(render_markdown(summary), encoding='utf-8')
    save_csv(args.out / 'cases.csv', all_cases,
             ['track', 'case', 'category', 'status', 'mean_similarity', 'accepted',
              'detected', 'localized', 'reference_segments', 'candidate_segments',
              'edit_index', 'flagged_segments', 'error'])
    save_csv(args.out / 'segments.csv', all_segments,
             ['track', 'case', 'category', 'segment', 'similarity', 'flagged',
              'is_replaced_target'])
    save_csv(args.out / 'sweep.csv', table,
             ['threshold', 'tp', 'fn', 'fp', 'tn', 'tpr', 'fpr', 'youden_j'])
    if not args.no_plots:
        make_plot(table, args.out / 'threshold_sweep.png')

    print(f"Completed: {good_tracks} tracks, {len(all_cases)} cases.")
    print(f"Report tables: {args.out / 'summary.md'}")
    if errors:
        print(f"WARNING: {len(errors)} cases or files could not be tested.")
    if not all(value is True for value in crypto.values() if value is not None):
        print('WARNING: One or more cryptographic checks did not pass.')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
