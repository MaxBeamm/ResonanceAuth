"""Tests for persistent artist signing keys and independently pinned verification."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from artist_keys import create_artist_key, load_artist_key, trust_artist, trusted_name
from core import (export_segment_proof, init_db, register, verify,
                  verify_segment_proof)


class ArtistKeyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.db = self.folder / 'recordings.db'
        self.trust = self.folder / 'trusted.json'
        init_db(self.db)
        self.vectors = [[1.0, 2.0], [2.0, 3.0], [3.0, 4.0]]

    def make_key(self, artist, filename):
        key_file = self.folder / filename
        public_file = create_artist_key(artist, key_file, 'a-long-test-password')
        return key_file, public_file

    @patch('core.fingerprints')
    def test_reuses_key_and_requires_trust(self, mock_fingerprints):
        mock_fingerprints.return_value = self.vectors
        private, public = self.make_key('Sample Artist', 'artist.pem')
        first, _ = register(self.db, 'Song One', 'song.wav',
                            key_file=private, password='a-long-test-password')
        second, _ = register(self.db, 'Song Two', 'song.wav',
                             key_file=private, password='a-long-test-password')

        with sqlite3.connect(self.db) as conn:
            keys = [row[0] for row in conn.execute(
                'SELECT public_key FROM recordings ORDER BY id'
            ).fetchall()]
        self.assertEqual(keys[0], keys[1])

        with self.assertRaisesRegex(ValueError, 'UNTRUSTED'):
            verify(self.db, first, 'song.wav', trusted_keys_path=self.trust)

        trust_artist(public, self.trust)
        self.assertEqual(trusted_name(keys[0], self.trust), 'Sample Artist')
        self.assertEqual(len(verify(self.db, first, 'song.wav',
                                    trusted_keys_path=self.trust)), 3)
        self.assertEqual(len(verify(self.db, second, 'song.wav',
                                    trusted_keys_path=self.trust)), 3)

        proof = export_segment_proof(self.db, first, 2)
        self.assertTrue(verify_segment_proof(proof, trusted_keys_path=self.trust))

        # A second, otherwise valid signing key must not be trusted.
        another_private, _ = self.make_key('Different Artist', 'other.pem')
        untrusted_id, _ = register(
            self.db, 'Another', 'song.wav',
            key_file=another_private, password='a-long-test-password'
        )
        with self.assertRaisesRegex(ValueError, 'UNTRUSTED'):
            verify(self.db, untrusted_id, 'song.wav',
                   trusted_keys_path=self.trust)

    def test_key_password_and_pin_substitution(self):
        private, public = self.make_key('Sample Artist', 'artist.pem')
        with self.assertRaises(ValueError):
            load_artist_key(private, 'wrong-password')
        trust_artist(public, self.trust)

        another_private, another_public = self.make_key('Sample Artist', 'other.pem')
        with self.assertRaisesRegex(ValueError, 'already pinned'):
            trust_artist(another_public, self.trust)

        self.assertNotEqual(private.read_bytes(), another_private.read_bytes())


if __name__ == '__main__':
    unittest.main()
