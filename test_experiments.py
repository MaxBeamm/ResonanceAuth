"""Unit tests for the report calculations (synthetic numbers, not research results)."""
import unittest

from experiments import aggregate, percent, threshold_table


class ReportMetricsTests(unittest.TestCase):
    def test_percent_without_samples(self):
        self.assertIsNone(percent(0, 0))
        self.assertEqual(percent(3, 4), 75)

    def test_acceptance_excludes_failed_cases(self):
        cases = [
            {'case': 'mp3_128k', 'status': 'ok', 'accepted': True,
             'mean_similarity': 0.96},
            {'case': 'mp3_128k', 'status': 'ok', 'accepted': False,
             'mean_similarity': 0.82},
            {'case': 'mp3_128k', 'status': 'error'},
        ]
        result = aggregate(cases, 'mp3_128k', 'accepted')
        self.assertEqual(result['trials'], 2)
        self.assertEqual(result['rate_percent'], 50)
        self.assertAlmostEqual(result['mean_similarity'], 0.89)

    def test_threshold_confusion_counts(self):
        segments = [
            {'category': 'benign', 'case': 'original', 'similarity': 0.98,
             'is_replaced_target': False},
            {'category': 'benign', 'case': 'volume_up', 'similarity': 0.87,
             'is_replaced_target': False},
            {'category': 'edit', 'case': 'replace', 'similarity': 0.20,
             'is_replaced_target': True},
            {'category': 'edit', 'case': 'replace', 'similarity': 0.98,
             'is_replaced_target': False},
        ]
        rows, best = threshold_table(segments, 0.80, 0.90, 0.10)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['tp'], 1)
        self.assertEqual(rows[0]['fp'], 0)
        self.assertEqual(best['threshold'], 0.8)

    def test_missing_positive_samples(self):
        rows, best = threshold_table([
            {'category': 'benign', 'case': 'original', 'similarity': 0.99,
             'is_replaced_target': False}
        ], 0.5, 1.0, 0.1)
        self.assertEqual(rows, [])
        self.assertIsNone(best)


if __name__ == '__main__':
    unittest.main()
