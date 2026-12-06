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
        self.resize(760, 560)
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.addWidget(QLabel('<h2>ResonanceAuth</h2>'))
        layout.addWidget(QLabel('Local prototype • fingerprints remain in your local SQLite database'))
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
        self.start_work(lambda: register(DB, title, path), self.register_done)

    @Slot(object)
    def register_done(self, result):
        record_id, count = result
        self.refresh()
        self.output.setPlainText(f'Registered recording ID {record_id}\nSigned {count} segments.\n\n'
            'Demo caveat: keys are generated during registration; artist identity is NOT authenticated.')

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
            valid = verify_segment_proof(proof)
            if valid:
                message = (
                    'VALID: the segment fingerprint belongs to the signed reference.\n'
                    'The public key came from the proof file, so artist identity '
                    'is NOT independently verified.'
                )
            else:
                message = 'INVALID: the fingerprint, proof, or signature did not verify.'
            self.output.setPlainText(message)
        except Exception as exc:
            QMessageBox.warning(self, 'Could not check proof', str(exc))

    def do_verify(self):
        record_id, path = self.choice.currentData(), self.verify_path.text()
        if record_id is None or not path:
            QMessageBox.warning(self, 'Missing information', 'Choose a registered song and an audio file.')
            return
        tau = self.threshold.value()
        self.start_work(lambda: verify(DB, record_id, path, tau), self.verify_done)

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
