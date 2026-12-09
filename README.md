# ResonanceAuth

CIS 628 Introduction to Cryptography - Final Project
Max Beam and Henry Fu

ResonanceAuth is a Python desktop app that checks whether an audio recording matches a signed reference. It uses audio fingerprints so small changes like MP3 compression don't automatically fail, but it can flag segments that sound different. For the crypto part it uses SHA-256 Merkle trees and Ed25519 signatures.

This was made as a class project, not a finished music authentication service.

## Files

- `app.py` - desktop app
- `core.py` - audio fingerprints, signing, and verification
- `artist_keys.py` - makes encrypted artist keys and keeps a trusted public key list
- `segment_proof.py` - export/check a Merkle proof from the terminal
- `experiments.py` - runs the experiments used in our report
- `test_*.py` - basic unit tests
- `requirements.txt` - required Python packages
- `results/` - saved results from our experiments (if included in the submission)

## Setup (Windows)

You need Python 3.11 or 3.12, preferably 64-bit. Open PowerShell in this folder.

Create a virtual environment and install the packages:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

If `py -3.12` doesn't work but you already have Python installed, try `python -m venv .venv` instead.

Start the program:

```powershell
.\.venv\Scripts\python.exe app.py
```

The first start might take a little time because of the audio libraries.

## Quick demo in the app

You will need an audio file to test with. WAV is the easiest format to start with. A recording at least 20 seconds long is good for trying a few segments.

1. Click **Create artist key**. Enter a name like "Test Artist", choose a password of at least 12 characters, and save the key somewhere on your computer.
2. The app creates an encrypted private key (`.pem`) and a matching public key file ending in `_public.json`. Keep the private key and password private.
3. Enter a song title, select the original audio file, and click **Register and sign recording**. Enter the key password when asked.
4. Click **Trust artist public key** and pick the `_public.json` file you just made. This is needed before the app will accept that signing key during verification.
5. Pick the registered song and choose a file under the verification section. Click **Verify selected recording**.
6. First try the same audio file. Then try an MP3 version or an edited version and compare the segment scores.

You can create and trust your own test key for this demo. You do not need an account. In a real system, a public key should only be trusted after checking that it actually belongs to the artist.

The app shows the similarity score and match/flagged result for each five-second segment. The normal threshold is 0.90. It also checks the stored reference's signature before comparing the audio.

The local reference database is created in `%USERPROFILE%\.resonanceauth\references.sqlite3`. The trusted keys are in a separate file in the same folder. You do not need to copy over somebody else's database or private key to test the program.

## Merkle proof demo

After registering a song, select it and click **Save segment proof**. Enter a segment number starting from 1. The program saves a JSON proof for that segment. You can use **Check proof file** to check the saved proof.

There is also a command line option (replace 1 with a recording ID and 3 with a segment number):

```powershell
.\.venv\Scripts\python.exe segment_proof.py export 1 3 segment3.json
.\.venv\Scripts\python.exe segment_proof.py check segment3.json
```

A valid proof means the fingerprint belongs to the signed reference. It does not mean the audio file is an exact match or that the signer is a verified real-world artist.

## Running the experiments

This is separate from the desktop app. You need some real music/audio files at least 20 seconds long. Put them in a folder named `test_audio` inside the project folder, or use your own folder path. The script uses up to the first 30 seconds of each file by default.

For MP3 128 kbps and 64 kbps tests, install FFmpeg and make sure `ffmpeg -version` runs in PowerShell. The rest of the experiments can run without it, but the MP3 cases will be skipped.

Example:

```powershell
.\.venv\Scripts\python.exe experiments.py --input ".\test_audio" --out ".\experiment_results\run1"
```

Use a **new** output folder each time (for example `run2` for the second run).

The script runs:
- normal audio, MP3, volume and EQ changes
- replacing, inserting, and deleting a five-second segment
- a sweep of different similarity thresholds
- signing, trusted-key, and Merkle-proof checks

When it finishes, the output folder has `summary.md`, `summary.json`, `cases.csv`, `segments.csv`, `sweep.csv`, a threshold graph, and generated test audio. To read the summary:

```powershell
Get-Content ".\experiment_results\run1\summary.md"
```

The submitted `results` folder has the measurements used in the report, so you don't have to rerun the experiments just to see our results.

## Unit tests

From this folder, run:

```powershell
.\.venv\Scripts\python.exe -m unittest test_artist_keys test_merkle_proof test_experiments
```

## Things to know

- Audio is split into fixed five-second segments. Adding or removing audio can shift later segments out of alignment.
- Our edit tests replace a segment with noise, which is easier to catch than some more subtle musical edits.
- Volume normalization helps explain why volume changes score very close to 1.0.
- The experiment results used four recordings and are not a guarantee that the same accuracy will hold for every song.
- Trusted public keys are added manually. The app checks signatures but does not prove someone's legal identity.
- Everything runs locally; this is a prototype for class.
