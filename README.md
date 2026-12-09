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

3. Run the **final-report experiments** on REAL audio (20+ seconds each)

```powershell
.\.venv\Scripts\python.exe experiments.py --input "C:\clips" --out experiment_results\run1
```

Or choose individual WAV/MP3 files:

```powershell
.\.venv\Scripts\python.exe experiments.py --input clip1.wav clip2.wav --out experiment_results\run2
```

Requirements: `ffmpeg` on PATH for the *exact* 128/64 kbps MP3 cases.
If FFmpeg is missing those cases are recorded as unavailable, not counted
as successful. The script requires real audio inputs and does **not**
invent synthetic results or use your normal local recordings database.
Run with `--help` for threshold and length options.

Output: `summary.md` (report-ready tables), `summary.json`, `cases.csv`,
`segments.csv`, `sweep.csv`, `threshold_sweep.png` and test audio.
Each output directory must be empty/new.

## Try it
1. Select an original WAV file at least 5 seconds long, enter a title, and click **Register and sign recording**.
2. Choose the registered song, select the same WAV file under **Recording to check**, and click **Verify selected recording**.
3. Try a converted MP3 and inspect the segment scores. Try an edited version too.

References are stored in `%USERPROFILE%\.resonanceauth\references.sqlite3`.

## Final-report experiments

`experiments.py` is intentionally a concise **report-focused** runner and
replaces the previous Phase 3 harness. It produces four sets of results:

1. **Benign transforms**: original recording, MP3 128/64 kbps, 1.5x/0.5x
   volume, bass boost and treble boost. Reports full-recording acceptance
   rate and mean segment cosine similarity for each transformation.
2. **Meaningful edits**: replace one middle five-second segment with
   filtered noise, insert one segment, and delete one segment. Reports
   detection rate. Exact localization is evaluated **only** for replacement;
   insertions/deletions can shift fixed segment alignment.
3. **Threshold calibration**: compares benign segment scores (negatives)
   to intentionally replaced segments (positives), calculates TPR, FPR,
   Youden J and the best threshold from a sweep. Also reports segment
   false-alarm rate at the default 0.90 threshold. The threshold is selected
   on the *same* clips, so don't claim out-of-sample performance.
4. **Cryptographic tests**: manually trusted vs untrusted artist keys,
   persistent key reuse, modified reference fingerprints, and modified
   Merkle proofs. The test keys, trust registry and SQLite database exist
   only in a temporary folder and are deleted after each run.

Run (Windows PowerShell):

```powershell
.\.venv\Scripts\python.exe experiments.py --input "C:\clips" --out experiment_results\run1
Get-Content experiment_results\run1\summary.md
```

Use multiple real royalty-free/public-domain recordings of at least 20 seconds
each (30 seconds is convenient). The runner trims each recording to a whole
number of five-second segments and a maximum 30-second duration by default.

**Caveats:** The replacement case uses unrelated filtered noise, not necessarily
a different piece of music. This is a narrow modification test, not evidence
of robustness against every edit. Amplitude normalization makes volume changes
mostly invariant. Missing FFmpeg or case failures are listed explicitly and
excluded from denominators; check the warnings before copying numbers into
the final report. Review all test descriptions and measured outputs honestly.

## Persistent artist keys and independent trust

The desktop application now supports password-protected, reusable Ed25519
artist keys. A song can be signed with the same key as other songs by that
artist. This is a **local proof of concept**, not verified music ownership.

### Demo in the desktop app

1. Click **Create artist key** and enter an artist label plus a password
   (12 or more characters). Save the encrypted `.pem` private key. The app
   also creates a shareable `_public.json` file containing the artist label
   and public key.
2. The private key is selected automatically. Register two audio files using
   **Register and sign recording**. Enter the same key password each time.
   Both references will be signed using the same Ed25519 identity.
3. Independently obtain and verify the artist's public-key fingerprint.
   Click **Trust artist public key**, select their public JSON file, inspect
   the SHA-256 fingerprint, and explicitly confirm trust. This pins the key
   in `%USERPROFILE%\\.resonanceauth\\trusted_artists.json` — a separate
   file from the recordings SQLite database.
4. Select a registered song and verify an audio file. The GUI *requires*
   the recording's signer to appear in your separate trusted-key list
   before validating the signature and comparing the fingerprints.
5. Try registering a song with a different artist private key. Unless you
   explicitly trust its public key too, the verifier returns **UNTRUSTED**.
   The **Check proof file** button also checks this trust list.

**Protect the private PEM file and its password.** Never share the PEM or
commit it to GitHub. Back it up somewhere secure; if you lose it or the
password, you cannot sign more recordings under that identity. Generated
public JSON files are designed to be shared, but their fingerprint must
be confirmed through a separate trusted channel before import.

**Existing recordings are preserved.** Old registration records remain in
SQLite. The experiment script still uses its original demo signing flow
and its internal signature checks; the new GUI intentionally requires
a pinned signer. Old demo records will show as untrusted unless their
original public key has been separately pinned, and those old demo
private keys were not saved.

**Important limitation:** Accepting an artist name from a public JSON file
does *not* establish that person's real identity. The user has to verify
the name-to-key relationship independently. A compromised local computer
or altered trust file can still undermine authentication. The song title
itself is not signed.

Run the unit tests:

```powershell
.\\.venv\\Scripts\\python.exe -m unittest test_artist_keys.py test_merkle_proof.py
```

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
- **Identity trust is manually pinned, not independently certified**: the GUI now reuses encrypted artist keys and requires a separately maintained trusted-key list. Users must check the artist's public-key fingerprint through another trusted channel; public JSON labels alone are not proof of legal identity. The experiment script still creates one-time demo signing keys.
- Fingerprint processing settings are covered by the signature, but song titles are not. Do not treat displayed titles as authenticated artist claims.
- Signature validation detects accidental or isolated tampering with stored fingerprint data, not a fully compromised local computer.
- Segment comparison is aligned from time zero. Insertions and deletions can shift alignment.
- The threshold 0.90 is illustrative and must be experimentally calibrated. Averaged chroma/MFCC vectors are not collision-resistant.
- The implementation ignores trailing audio shorter than five seconds; future versions should define explicit padding/length rules.
- Audio decoding depends on installed codecs. Start with WAV files.
- Audio files are processed locally; no data is uploaded.

## Next milestones
1. Independently verify artist identities and protect the trust registry and private keys beyond this local demonstration.
2. Introduce a private FastAPI backend and move the SQLite fingerprint database there.
3. Have the desktop client upload audio securely for server-side matching and receive only results.
4. Add artist login, authorization, request limits, and safe upload handling before public deployment.
5. Calibrate thresholds and measure false positives, false negatives, and edit localization.
