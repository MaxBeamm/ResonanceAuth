from contextlib import closing
"""ResonanceAuth educational prototype. Not a production authentication service."""
import hashlib
import json
import sqlite3
from pathlib import Path

import librosa
import numpy as np
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives import serialization
from artist_keys import load_artist_key, public_bytes, trusted_name

RATE = 22050
SEGMENT_SECONDS = 5
FEATURE_VERSION = 'chroma12-mfcc13-mean-v1'


def fingerprints(path):
    audio, _ = librosa.load(str(path), sr=RATE, mono=True)
    length = RATE * SEGMENT_SECONDS
    if len(audio) < length:
        raise ValueError('Audio must be at least 5 seconds long.')
    # Normalize once per recording; handle silence safely.
    peak = np.max(np.abs(audio))
    if peak > 1e-9:
        audio = audio / peak
    out = []
    for offset in range(0, len(audio) - length + 1, length):
        clip = audio[offset:offset + length]
        chroma = librosa.feature.chroma_stft(y=clip, sr=RATE).mean(axis=1)
        mfcc = librosa.feature.mfcc(y=clip, sr=RATE, n_mfcc=13).mean(axis=1)
        v = np.concatenate([chroma, mfcc]).astype(np.float64)
        out.append([float(x) for x in np.round(v, 6)])
    return out


def encode_vector(vector):
    return json.dumps(vector, separators=(',', ':'), allow_nan=False).encode('utf-8')


def merkle_root(vectors):
    if not vectors:
        raise ValueError('No fingerprints to authenticate')
    layer = [hashlib.sha256(b'\x00' + encode_vector(v)).digest() for v in vectors]
    while len(layer) > 1:
        if len(layer) % 2:
            layer.append(layer[-1])
        layer = [hashlib.sha256(b'\x01' + layer[i] + layer[i+1]).digest()
                 for i in range(0, len(layer), 2)]
    return layer[0]




def merkle_proof(vectors, index):
    """Return the hashes needed to prove one fingerprint belongs to the root."""
    if not 0 <= index < len(vectors):
        raise IndexError('Segment number is out of range.')

    layer = [hashlib.sha256(b'\x00' + encode_vector(v)).digest() for v in vectors]
    proof = []
    while len(layer) > 1:
        if len(layer) % 2:
            layer.append(layer[-1])

        sibling = index ^ 1
        proof.append(layer[sibling].hex())
        layer = [hashlib.sha256(b'\x01' + layer[i] + layer[i + 1]).digest()
                 for i in range(0, len(layer), 2)]
        index //= 2

    return proof


def check_merkle_proof(vector, index, count, proof, expected_root):
    """Check a fingerprint against a root without needing the other fingerprints."""
    if not isinstance(index, int) or not isinstance(count, int):
        return False
    if count < 1 or not 0 <= index < count:
        return False

    try:
        current = hashlib.sha256(b'\x00' + encode_vector(vector)).digest()
        width = count

        for sibling_hex in proof:
            if width <= 1:
                return False  # Too many hashes in the proof.
            sibling = bytes.fromhex(sibling_hex)
            if len(sibling) != 32:
                return False

            # When a level has an odd number of nodes, the last one is duplicated.
            if width % 2 and index == width - 1 and sibling != current:
                return False

            if index % 2 == 0:
                current = hashlib.sha256(b'\x01' + current + sibling).digest()
            else:
                current = hashlib.sha256(b'\x01' + sibling + current).digest()

            index //= 2
            width = (width + 1) // 2

        return width == 1 and current == bytes.fromhex(expected_root)
    except (TypeError, ValueError, OverflowError):
        return False


def export_segment_proof(db_path, record_id, segment_number):
    """Make a small JSON-friendly proof for one registered song segment."""
    with closing(sqlite3.connect(db_path)) as conn, conn:
        row = conn.execute(
            'SELECT fingerprints, settings, signature, public_key '
            'FROM recordings WHERE id=?', (record_id,)
        ).fetchone()
    if row is None:
        raise ValueError('Recording not found.')

    vectors = json.loads(row[0])
    config = json.loads(row[1])
    if config != settings():
        raise ValueError('Unsupported reference settings.')
    if not 1 <= segment_number <= len(vectors):
        raise ValueError('Segment number is out of range.')

    root = merkle_root(vectors)
    # Check the reference before creating a proof from it.
    Ed25519PublicKey.from_public_bytes(row[3]).verify(
        row[2], signed_message(root, config)
    )

    index = segment_number - 1
    return {
        'segment': segment_number,
        'segment_count': len(vectors),
        'fingerprint': vectors[index],
        'siblings': merkle_proof(vectors, index),
        'root': root.hex(),
        'settings': config,
        'signature': row[2].hex(),
        'public_key': row[3].hex(),
    }


def verify_segment_proof(bundle, trusted_public_key=None, trusted_keys_path=None):
    """Verify a shared segment proof without opening the recordings database.

    trusted_public_key is optional for the classroom demo. Real applications
    must get the artist's trusted public key from somewhere independent.
    """
    try:
        config = bundle['settings']
        if config != settings():
            return False

        public_key = bytes.fromhex(bundle['public_key'])
        if trusted_public_key is not None and public_key != trusted_public_key:
            return False
        if trusted_keys_path is not None and trusted_name(public_key, trusted_keys_path) is None:
            return False

        root = bytes.fromhex(bundle['root'])
        if len(root) != 32:
            return False

        signature = bytes.fromhex(bundle['signature'])
        Ed25519PublicKey.from_public_bytes(public_key).verify(
            signature, signed_message(root, config)
        )

        return check_merkle_proof(
            bundle['fingerprint'],
            bundle['segment'] - 1,
            bundle['segment_count'],
            bundle['siblings'],
            bundle['root'],
        )
    except (KeyError, TypeError, ValueError, IndexError, InvalidSignature):
        return False

def signed_message(root, settings):
    return b'ResonanceAuth-v1\x00' + root + b'\x00' + json.dumps(
        settings, sort_keys=True, separators=(',', ':')).encode('utf-8')


def settings():
    return {'sample_rate': RATE, 'segment_seconds': SEGMENT_SECONDS,
            'feature_version': FEATURE_VERSION}


def init_db(path):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS recordings (
            id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
            fingerprints TEXT NOT NULL, settings TEXT NOT NULL,
            signature BLOB NOT NULL, public_key BLOB NOT NULL)''')


def register(db_path, title, audio_path, key_file=None, password=None):
    if not title.strip():
        raise ValueError('Please enter a title.')
    vectors = fingerprints(audio_path)
    root = merkle_root(vectors)
    config = settings()
    # Existing experiment scripts can still use one-time demo keys. The desktop
    # application passes a persistent, password-protected artist key instead.
    if key_file is None:
        private_key = Ed25519PrivateKey.generate()
    else:
        if password is None:
            raise ValueError('Artist key password is required.')
        private_key = load_artist_key(key_file, password)
    signature = private_key.sign(signed_message(root, config))
    public_key = public_bytes(private_key.public_key())
    with closing(sqlite3.connect(db_path)) as conn, conn:
        cur = conn.execute('INSERT INTO recordings (title, fingerprints, settings, signature, public_key) VALUES (?, ?, ?, ?, ?)',
            (title.strip(), json.dumps(vectors), json.dumps(config), signature, public_key))
        return cur.lastrowid, len(vectors)


def recordings(db_path):
    with closing(sqlite3.connect(db_path)) as conn, conn:
        return conn.execute('SELECT id, title FROM recordings ORDER BY id DESC').fetchall()


def cosine(a, b):
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    denom = np.linalg.norm(a) * np.linalg.norm(b)
    return float(np.dot(a, b) / denom) if denom > 1e-12 else (1.0 if np.allclose(a, b) else 0.0)


def verify(db_path, record_id, audio_path, threshold=0.90, trusted_keys_path=None):
    with closing(sqlite3.connect(db_path)) as conn, conn:
        row = conn.execute('SELECT fingerprints, settings, signature, public_key FROM recordings WHERE id=?',
                           (record_id,)).fetchone()
    if row is None:
        raise ValueError('Recording not found.')
    vectors = json.loads(row[0])
    config = json.loads(row[1])
    if config != settings():
        raise ValueError('Unsupported reference fingerprint settings.')
    root = merkle_root(vectors)
    if trusted_keys_path is not None and trusted_name(row[3], trusted_keys_path) is None:
        raise ValueError('UNTRUSTED signer: import the artist public key independently first.')
    Ed25519PublicKey.from_public_bytes(row[3]).verify(row[2], signed_message(root, config))
    incoming = fingerprints(audio_path)
    results = []
    for i in range(max(len(vectors), len(incoming))):
        score = cosine(vectors[i], incoming[i]) if i < min(len(vectors), len(incoming)) else None
        results.append({'segment': i+1, 'start_s': i*SEGMENT_SECONDS,
                        'end_s': (i+1)*SEGMENT_SECONDS, 'similarity': score,
                        'match': score is not None and score >= threshold})
    return results
