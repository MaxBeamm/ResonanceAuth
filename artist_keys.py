"""Local artist keys and a separate list of public keys the verifier trusts."""
import json
import os
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey, Ed25519PublicKey,
)

HOME = Path.home() / '.resonanceauth'
TRUSTED_KEYS = HOME / 'trusted_artists.json'


def public_bytes(key):
    return key.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


def create_artist_key(artist, private_path, password):
    """Save an encrypted private key and a shareable public-key JSON file."""
    artist = artist.strip()
    if not artist:
        raise ValueError('Enter an artist name.')
    if not password or len(password) < 12:
        raise ValueError('Use a password of at least 12 characters.')

    private_path = Path(private_path)
    public_path = private_path.with_name(private_path.stem + '_public.json')
    private_path.parent.mkdir(parents=True, exist_ok=True)

    key = Ed25519PrivateKey.generate()
    encrypted = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.BestAvailableEncryption(password.encode('utf-8')),
    )
    public_info = {
        'artist': artist,
        'public_key': public_bytes(key.public_key()).hex(),
    }

    # Exclusive creation prevents overwriting a key that already signs songs.
    with private_path.open('xb') as f:
        f.write(encrypted)
    if os.name != 'nt':
        private_path.chmod(0o600)
    try:
        with public_path.open('x', encoding='utf-8') as f:
            json.dump(public_info, f, indent=2)
    except Exception:
        private_path.unlink()
        raise
    return public_path


def load_artist_key(private_path, password):
    data = Path(private_path).read_bytes()
    key = serialization.load_pem_private_key(
        data, password=password.encode('utf-8'),
    )
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError('This is not an Ed25519 private key.')
    return key


def trusted_artists(path=TRUSTED_KEYS):
    path = Path(path)
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError('Trusted artist file is invalid.')
    return data


def trust_artist(public_file, path=TRUSTED_KEYS):
    """Explicitly pin a public key from a separately supplied artist file."""
    info = json.loads(Path(public_file).read_text(encoding='utf-8'))
    artist = info['artist'].strip()
    public_key = bytes.fromhex(info['public_key'])
    if not artist or len(public_key) != 32:
        raise ValueError('Invalid artist name or Ed25519 public key.')
    Ed25519PublicKey.from_public_bytes(public_key)

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    entries = trusted_artists(path)
    # A label must not silently change to a different key.
    for known_key, known_artist in entries.items():
        if known_artist == artist and known_key != public_key.hex():
            raise ValueError('This artist name is already pinned to another key.')
    entries[public_key.hex()] = artist
    # This is local trust configured by the verifier, not the recording DB.
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(entries, indent=2), encoding='utf-8')
    temp.replace(path)
    return artist, public_key.hex()


def trusted_name(public_key, path=TRUSTED_KEYS):
    return trusted_artists(path).get(public_key.hex())
