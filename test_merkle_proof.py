"""Small unit tests for the Merkle proof helpers."""
import copy
import hashlib
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core import (check_merkle_proof, merkle_proof, merkle_root,
                  settings, signed_message, verify_segment_proof)


class MerkleProofTests(unittest.TestCase):
    def test_all_segment_positions(self):
        for count in (1, 2, 3, 4, 5, 7, 8):
            vectors = [[float(i), float(i + 1)] for i in range(count)]
            root = merkle_root(vectors).hex()
            for index in range(count):
                proof = merkle_proof(vectors, index)
                self.assertTrue(check_merkle_proof(
                    vectors[index], index, count, proof, root
                ))

    def test_modified_fingerprint_and_hash(self):
        vectors = [[1.0, 2.0], [3.0, 4.0], [5.0, 6.0]]
        root = merkle_root(vectors).hex()
        proof = merkle_proof(vectors, 1)
        self.assertFalse(check_merkle_proof([9.0, 9.0], 1, 3, proof, root))
        changed = proof.copy()
        changed[0] = hashlib.sha256(b'wrong').hexdigest()
        self.assertFalse(check_merkle_proof(vectors[1], 1, 3, changed, root))
        self.assertFalse(check_merkle_proof(vectors[1], 2, 3, proof, root))
        self.assertFalse(check_merkle_proof(vectors[1], 1, 3, proof[:-1], root))

    def test_signed_bundle(self):
        vectors = [[1.0, 2.0], [3.0, 4.0], [5.0, 6.0]]
        private_key = Ed25519PrivateKey.generate()
        public_key = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        root = merkle_root(vectors)
        bundle = {
            'segment': 2,
            'segment_count': len(vectors),
            'fingerprint': vectors[1],
            'siblings': merkle_proof(vectors, 1),
            'root': root.hex(),
            'settings': settings(),
            'signature': private_key.sign(signed_message(root, settings())).hex(),
            'public_key': public_key.hex(),
        }
        self.assertTrue(verify_segment_proof(bundle, trusted_public_key=public_key))
        self.assertFalse(verify_segment_proof(bundle, trusted_public_key=b'bad key'))
        tampered = copy.deepcopy(bundle)
        tampered['fingerprint'][0] = 999.0
        self.assertFalse(verify_segment_proof(tampered))
        tampered = copy.deepcopy(bundle)
        tampered['signature'] = '00' * 64
        self.assertFalse(verify_segment_proof(tampered))


if __name__ == '__main__':
    unittest.main()
