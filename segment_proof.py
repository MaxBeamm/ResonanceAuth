"""Export and check proofs for individual registered audio segments.

Examples:
    python segment_proof.py export 1 3 segment3.json
    python segment_proof.py check segment3.json
"""
import argparse
import json
from pathlib import Path

from core import export_segment_proof, verify_segment_proof


DB = Path.home() / '.resonanceauth' / 'references.sqlite3'


def main():
    parser = argparse.ArgumentParser(description='ResonanceAuth segment proofs')
    commands = parser.add_subparsers(dest='command', required=True)

    export = commands.add_parser('export', help='Save a proof for a registered segment')
    export.add_argument('record_id', type=int)
    export.add_argument('segment', type=int, help='Segment number, starting at 1')
    export.add_argument('output', type=Path)

    check = commands.add_parser('check', help='Check a saved proof')
    check.add_argument('file', type=Path)

    args = parser.parse_args()

    if args.command == 'export':
        proof = export_segment_proof(DB, args.record_id, args.segment)
        args.output.write_text(json.dumps(proof, indent=2), encoding='utf-8')
        print(f'Saved segment {args.segment} proof to {args.output}')
    else:
        proof = json.loads(args.file.read_text(encoding='utf-8'))
        if verify_segment_proof(proof):
            print('VALID: fingerprint belongs to the signed reference.')
            print('Note: the public key in this file is not independently trusted.')
        else:
            print('INVALID: proof or signature check failed.')
            raise SystemExit(1)


if __name__ == '__main__':
    main()
