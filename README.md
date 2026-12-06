# ResonanceAuth — Windows desktop prototype

This is an initial educational implementation of the audio authentication pipeline. It is **not** production-ready and does not prove artist identity.

## Requirements
- Windows 10/11
- Python 3.11 or 3.12 (64-bit)

## Setup
All commands are PowerShell, run from the repo root.

1. One-time setup
cd "ResonanceAuth"
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
If py -3.12 is unavailable:

python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

2. Run the desktop app
.\.venv\Scripts\python.exe app.py

3. Run the Phase 3 experiments
On a folder of real audio clips:
.\.venv\Scripts\python.exe experiments.py --input "C:\clips" --out experiment_results\run1

On specific files:
.\.venv\Scripts\python.exe experiments.py --input clip1.wav clip2.wav --out experiment_results\run1

Narrow the threshold sweep:
.\.venv\Scripts\python.exe experiments.py --input "C:\clips" --sweep-min 0.80 --sweep-step 0.002 --out experiment_results\run1

Skip plots for a faster run:
.\.venv\Scripts\python.exe experiments.py --input "C:\clips" --no-plots --out experiment_results\run1

Smoke test with built-in synthetic audio only:
.\.venv\Scripts\python.exe experiments.py --synthetic --out experiment_results\synthetic_test

Run with no arguments (defaults to synthetic):
.\.venv\Scripts\python.exe experiments.py

4. Useful options
Option	Meaning
--input, -i	                                            Audio files or folders to test
--synthetic	                                            Add the built-in smoke-test corpus
--out, -o	                                            Output folder (must be new or empty)
--threshold	                                            Default cosine threshold, default 0.90
--sweep-min / --sweep-max / --sweep-step	            Threshold sweep range
--mp3-bitrates	                                        MP3 targets, default 128 64
--limit	                                                Max number of tracks
--max-seconds	                                        Trim each track to whole segments
--no-plots	                                            Skip PNG generation

5. View results
Get-Content experiment_results\run1\summary.md
Invoke-Item experiment_results\run1\plots

The main files are summary.md, summary.json, cases.csv, segments.csv, and sweep.csv. Use real royalty-free/public-domain clips for the actual Phase 3 results — the synthetic numbers are only a harness smoke test.

## Try it
1. Select an original WAV file at least 5 seconds long, enter a title, and click **Register and sign recording**.
2. Choose the registered song, select the same WAV file under **Recording to check**, and click **Verify selected recording**.
3. Try a converted MP3 and inspect the segment scores. Try an edited version too.

References are stored in `%USERPROFILE%\.resonanceauth\references.sqlite3`.

## Phase 3 experiments

`experiments.py` runs the transformation and threshold study from the project guide
against the real `core.py` pipeline. It registers each input clip, builds benign
and meaningful transform variants, verifies them, and writes per-case/per-segment
CSVs, `summary.json`, `summary.md`, a threshold sweep, and plots.

Run it on a directory of real royalty-free/public-domain clips (20-30 seconds each):

```powershell
.\.venv\Scripts\python.exe experiments.py --input C:\clips --out experiment_results\run1
```

Or on individual files, with a narrowed threshold sweep:

```powershell
.\.venv\Scripts\python.exe experiments.py --input clip1.wav clip2.wav `
    --sweep-min 0.80 --sweep-step 0.002 --out experiment_results\run1
```

Benign transforms: MP3 at 128 and 64 kbps, volume down/up, bass boost, treble
boost. Meaningful transforms: replace, delete, and insert a middle 5-second
segment. MP3 uses `ffmpeg` for exact bitrates when it is on `PATH`; otherwise it
falls back to libsndfile, which takes a quality level, so the measured bitrate is
approximate.

Outputs are written under `--out` (the directory must be new or empty):

- `cases.csv` — one row per transformed file
- `segments.csv` — one row per reference segment per case
- `sweep.csv` — full threshold sweep
- `summary.json` / `summary.md` — configuration, environment, metrics, best tau
- `plots/` — similarity distribution, threshold trade-off, case heatmap
- `audio/` — generated reference and transformed files

`--synthetic` runs a deterministic built-in corpus. It is a smoke test of the
harness only; do not quote its numbers as evidence. The threshold calibration
treats benign segments as negatives and in-place replacement segments as
positives. Insert/delete cases are reported separately because fixed segment
alignment shifts after the edit, so their exact localization is undefined
without re-alignment.


## Merkle proofs for individual segments

The app can now export a proof for one five-second reference segment.
Select a registered recording, click **Save segment proof**, and enter the
segment number (starting at 1). The saved JSON contains that fingerprint,
the sibling hashes, the signed root, and the signing public key.

Click **Check proof file** to verify the JSON without opening the database.
Changing the fingerprint, a sibling hash, or the signature should make the
check fail. This checks membership in a signed reference, **not** whether
a different audio clip sounds the same. The normal Verify button still
does the audio comparison.

You can also use the terminal:

```powershell
.\.venv\Scripts\python.exe segment_proof.py export 1 3 segment3.json
.\.venv\Scripts\python.exe segment_proof.py check segment3.json
.\.venv\Scripts\python.exe -m unittest test_merkle_proof.py
```

Here, 1 is the registered recording ID and 3 is its third segment.

**Security note:** The demo proof includes its own public key. The signature
shows that the fingerprint belongs to the reference signed by that key,
but does not prove who owns the key. A real verifier must obtain the
artist's public key from a separate trusted source. Also, the existing
signature format does not separately sign the segment count.

## Security and correctness limitations
- **Local-only**: database fingerprints are not encrypted or remotely stored. This is an intermediate milestone before a private backend.
- **Artist identity is NOT authenticated**: the demo creates a new Ed25519 key per registration and stores its public key with the reference. An attacker who controls the database can replace both. The next milestone is independent artist-controlled keys and a trusted key registry.
- Fingerprint processing settings are covered by the signature, but song titles are not. Do not treat displayed titles as authenticated artist claims.
- Signature validation detects accidental or isolated tampering with stored fingerprint data, not a fully compromised local computer.
- Segment comparison is aligned from time zero. Insertions and deletions can shift alignment.
- The threshold 0.90 is illustrative and must be experimentally calibrated. Averaged chroma/MFCC vectors are not collision-resistant.
- The implementation ignores trailing audio shorter than five seconds; future versions should define explicit padding/length rules.
- Audio decoding depends on installed codecs. Start with WAV files.
- Audio files are processed locally; no data is uploaded.

## Next milestones
1. Separate artist signing from verification; pin trusted artist public keys.
2. Introduce a private FastAPI backend and move the SQLite fingerprint database there.
3. Have the desktop client upload audio securely for server-side matching and receive only results.
4. Add artist login, authorization, request limits, and safe upload handling before public deployment.
5. Calibrate thresholds and measure false positives, false negatives, and edit localization.
