import sys
import json
from pathlib import Path
from PySide6.QtCore import QObject, QThread, Signal, Slot
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout,
    QHBoxLayout, QLabel, QPushButton, QLineEdit, QFileDialog, QComboBox,
    QTextEdit, QDoubleSpinBox, QMessageBox, QTableWidget, QTableWidgetItem,
    QHeaderView, QInputDialog)
from core import (init_db, register, recordings, verify,
                  export_segment_proof, verify_segment_proof)
from artist_keys import (TRUSTED_KEYS, create_artist_key, trust_artist,
                         trusted_name)

DB = Path.home() / '.resonanceauth' / 'references.sqlite3'
DB.parent.mkdir(parents=True, exist_ok=True)
init_db(DB)

class Worker(QObject):
    done = Signal(object)
    failed = Signal(str)
    finished = Signal()
    def __init__(self, operation):
        super().__init__()
        self.operation = operation
    def run(self):
        try:
            self.done.emit(self.operation())
        except Exception as exc:
            self.failed.emit(f'{type(exc).__name__}: {exc}')
        finally:
            self.finished.emit()

class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('ResonanceAuth — Desktop Prototype')
        self.resize(780, 700)
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.addWidget(QLabel('<h2>ResonanceAuth</h2>'))
        layout.addWidget(QLabel('Local prototype • fingerprints remain in your local SQLite database'))
        layout.addWidget(QLabel('<h3>Artist signing key</h3>'))
        key_row = QHBoxLayout()
        self.key_path = QLineEdit()
        self.key_path.setPlaceholderText('Select your encrypted artist private key (.pem)')
        self.key_path.setReadOnly(True)
        key_row.addWidget(self.key_path)
        browse_key = QPushButton('Choose key')
        browse_key.clicked.connect(self.choose_artist_key)
        key_row.addWidget(browse_key)
        layout.addLayout(key_row)
        identity_row = QHBoxLayout()
        new_key = QPushButton('Create artist key')
        new_key.clicked.connect(self.new_artist_key)
        identity_row.addWidget(new_key)
        import_key = QPushButton('Trust artist public key')
        import_key.clicked.connect(self.import_artist_key)
        identity_row.addWidget(import_key)
        layout.addLayout(identity_row)
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText('Song title')
        layout.addWidget(self.title_edit)
        self.register_path = QLineEdit()
        self.register_path.setReadOnly(True)
        layout.addLayout(self.path_row('Original recording', self.register_path))
        self.register_btn = QPushButton('Register and sign recording')
        self.register_btn.clicked.connect(self.do_register)
        layout.addWidget(self.register_btn)
        layout.addWidget(QLabel('<h3>Verify a recording</h3>'))
        self.choice = QComboBox()
        layout.addWidget(self.choice)
        self.verify_path = QLineEdit()
        self.verify_path.setReadOnly(True)
        layout.addLayout(self.path_row('Recording to check', self.verify_path))
        threshold_row = QHBoxLayout()
        threshold_row.addWidget(QLabel('Experimental cosine threshold:'))
        self.threshold = QDoubleSpinBox()
        self.threshold.setRange(-1, 1)
        self.threshold.setDecimals(2)
        self.threshold.setSingleStep(0.05)
        self.threshold.setValue(0.90)
        threshold_row.addWidget(self.threshold)
        threshold_row.addStretch()
        layout.addLayout(threshold_row)
        self.verify_btn = QPushButton('Verify selected recording')
        self.verify_btn.clicked.connect(self.do_verify)
        layout.addWidget(self.verify_btn)
        proof_row = QHBoxLayout()
        save_proof_btn = QPushButton('Save segment proof')
        save_proof_btn.clicked.connect(self.save_proof)
        proof_row.addWidget(save_proof_btn)
        check_proof_btn = QPushButton('Check proof file')
        check_proof_btn.clicked.connect(self.check_proof)
        proof_row.addWidget(check_proof_btn)
        layout.addLayout(proof_row)
        self.results_table = QTableWidget(0, 4)
        self.results_table.setHorizontalHeaderLabels(
            ['Segment', 'Time range', 'Similarity (cosine)', 'Status'])
        self.results_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.results_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.results_table.verticalHeader().setVisible(False)
        self.results_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch)
        self.results_table.setVisible(False)
        layout.addWidget(self.results_table)
        self.output = QTextEdit()
        self.output.setReadOnly(True)
        layout.addWidget(self.output)
        self.refresh()

    def choose_artist_key(self):
        path, _ = QFileDialog.getOpenFileName(
            self, 'Choose artist private key', '', 'PEM key files (*.pem)'
        )
        if path:
            self.key_path.setText(path)

    def new_artist_key(self):
        artist, ok = QInputDialog.getText(self, 'New artist key', 'Artist name:')
        if not ok or not artist.strip():
            return
        password, ok = QInputDialog.getText(
            self, 'Protect private key', 'Choose password (12+ characters):',
            QLineEdit.EchoMode.Password
        )
        if not ok:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, 'Save encrypted artist private key',
            str(DB.parent / 'artist_private.pem'), 'PEM key files (*.pem)'
        )
        if not path:
            return
        try:
            public_path = create_artist_key(artist, path, password)
            self.key_path.setText(path)
            self.output.setPlainText(
                f'Encrypted artist key saved to: {path}\\n'
                f'Shareable public key saved to: {public_path}\\n\\n'
                'Back up the private key and remember its password. '
                'The verifier must separately trust the public key.'
            )
        except Exception as exc:
            QMessageBox.warning(self, 'Could not create key', str(exc))

    def import_artist_key(self):
        path, _ = QFileDialog.getOpenFileName(
            self, 'Choose artist public key', '', 'JSON files (*.json)'
        )
        if not path:
            return
        try:
            info = json.loads(Path(path).read_text(encoding='utf-8'))
            key_hex = info['public_key']
            import hashlib
            fingerprint = hashlib.sha256(bytes.fromhex(key_hex)).hexdigest()
            answer = QMessageBox.question(
                self, 'Trust this signing key?',
                f"Artist label: {info['artist']}\\n"
                f"SHA-256 public-key fingerprint:\\n{fingerprint}\\n\\n"
                'Only import this if you verified the artist and fingerprint '
                'through a separate trusted channel. Trust this key?'
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            name, _ = trust_artist(path)
            self.output.setPlainText(
                f'Trusted key pinned for {name}.\\n'
                'This is a local trust decision, not proof of legal ownership.'
            )
        except Exception as exc:
            QMessageBox.warning(self, 'Could not trust key', str(exc))

    def path_row(self, label, field):
        row = QHBoxLayout()
        row.addWidget(QLabel(label))
        row.addWidget(field, 1)
        button = QPushButton('Browse…')
        button.clicked.connect(lambda: self.pick_file(field))
        row.addWidget(button)
        return row

    def pick_file(self, field):
        path, _ = QFileDialog.getOpenFileName(self, 'Select audio file', '',
                                               'Audio files (*.wav *.mp3 *.flac *.ogg *.m4a);;All files (*)')
        if path:
            field.setText(path)

    def refresh(self):
        self.choice.clear()
        for record_id, title in recordings(DB):
            self.choice.addItem(f'{title} (ID {record_id})', record_id)

    def start_work(self, operation, on_done):
        self.register_btn.setEnabled(False)
        self.verify_btn.setEnabled(False)
        self.output.setPlainText('Processing audio…')
        self.results_table.setRowCount(0)
        self.results_table.setVisible(False)
        # Keep references until Qt signals that the thread has stopped.
        self.thread = QThread(self)
        self.worker = Worker(operation)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        # Window methods are QObject slots: queued delivery updates widgets only
        # on the GUI thread, even when emitted from the worker thread.
        self.worker.done.connect(on_done)
        self.worker.failed.connect(self.work_failed)
        self.worker.finished.connect(self.thread.quit)
        self.worker.finished.connect(self.worker.deleteLater)
        self.thread.finished.connect(self.thread.deleteLater)
        self.thread.finished.connect(self.enable_buttons)
        self.thread.start()

    @Slot(str)
    def work_failed(self, message):
        self.output.setPlainText('Error: ' + message)

    @Slot()
    def enable_buttons(self):
        self.register_btn.setEnabled(True)
        self.verify_btn.setEnabled(True)

    def do_register(self):
        title, path = self.title_edit.text(), self.register_path.text()
        if not title.strip() or not path:
            QMessageBox.warning(self, 'Missing information', 'Enter a song title and select original audio.')
            return
        key_path = self.key_path.text()
        if not key_path:
            QMessageBox.warning(self, 'Signing key required',
                                'Create or choose an artist private key first.')
            return
        password, ok = QInputDialog.getText(
            self, 'Unlock artist key', 'Artist key password:',
            QLineEdit.EchoMode.Password
        )
        if not ok:
            return
        self.start_work(
            lambda: register(DB, title, path, key_file=key_path, password=password),
            self.register_done
        )

    @Slot(object)
    def register_done(self, result):
        record_id, count = result
        self.refresh()
        self.output.setPlainText(f'Registered recording ID {record_id}\nSigned {count} segments.\n\n'
            'This recording was signed with your selected persistent key.\\n'
            'A verifier must separately pin its public key.')

    def save_proof(self):
        record_id = self.choice.currentData()
        if record_id is None:
            QMessageBox.warning(self, 'No recording', 'Register a song first.')
            return

        number, ok = QInputDialog.getInt(
            self, 'Segment proof', 'Segment number (starting at 1):', 1, 1
        )
        if not ok:
            return

        path, _ = QFileDialog.getSaveFileName(
            self, 'Save proof', f'segment_{number}_proof.json', 'JSON files (*.json)'
        )
        if not path:
            return

        try:
            proof = export_segment_proof(DB, record_id, number)
            Path(path).write_text(json.dumps(proof, indent=2), encoding='utf-8')
            self.output.setPlainText(
                f'Saved proof for segment {number} to:\n{path}\n\n'
                'This proof authenticates a reference fingerprint, not the audio itself.'
            )
        except Exception as exc:
            QMessageBox.warning(self, 'Could not save proof', str(exc))

    def check_proof(self):
        path, _ = QFileDialog.getOpenFileName(
            self, 'Choose a proof', '', 'JSON files (*.json)'
        )
        if not path:
            return

        try:
            proof = json.loads(Path(path).read_text(encoding='utf-8'))
            valid = verify_segment_proof(proof, trusted_keys_path=TRUSTED_KEYS)
            if valid:
                message = (
                    'VALID: the segment fingerprint belongs to the signed reference.\n'
                    'The signer key matches your separate trusted artist list. '
                    'Artist identity depends on how you verified that key.'
                )
            else:
                message = ('INVALID or UNTRUSTED: check the fingerprint, signature, '
                           'and pinned artist public key.')
            self.output.setPlainText(message)
        except Exception as exc:
            QMessageBox.warning(self, 'Could not check proof', str(exc))

    def do_verify(self):
        record_id, path = self.choice.currentData(), self.verify_path.text()
        if record_id is None or not path:
            QMessageBox.warning(self, 'Missing information', 'Choose a registered song and an audio file.')
            return
        tau = self.threshold.value()
        self.start_work(lambda: verify(DB, record_id, path, tau,
                                     trusted_keys_path=TRUSTED_KEYS), self.verify_done)

    @Slot(object)
    def verify_done(self, results):
        self.results_table.setRowCount(len(results))
        matched = 0
        for row, item in enumerate(results):
            similarity = item['similarity']
            score = ('N/A' if similarity is None
                     else f"{similarity:.3f} ({similarity * 100:.1f}%)")
            status = 'MATCH' if item['match'] else 'FLAGGED'
            matched += bool(item['match'])
            values = (
                str(item['segment']),
                f"{item['start_s']}–{item['end_s']} s",
                score,
                status,
            )
            for col, value in enumerate(values):
                self.results_table.setItem(row, col, QTableWidgetItem(value))
        self.results_table.setVisible(True)
        self.output.setPlainText(
            'Reference signature: VALID (against stored key; artist identity not established)\n'
            f'Segments matching: {matched}/{len(results)}\n'
            'Similarity is a cosine score; the percentage shown is score × 100, '
            'not an authentication probability.\n'
            'Note: threshold is experimental; alignment and adversarial '
            'robustness are not established.'
        )

if __name__ == '__main__':
    app = QApplication(sys.argv)
    window = Window()
    window.show()
    sys.exit(app.exec())
