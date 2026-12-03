import csv
import json
from pathlib import Path
import tempfile
import unittest

from evaluator import COLUMNS, digest, evaluate, speed, stat
from collections import Counter

FIXTURE = Path(__file__).resolve().parents[1] / 'fixtures'
PATHS = dict(labels=FIXTURE/'labels.csv', commands=FIXTURE/'command-observations.jsonl',
             timing=FIXTURE/'timing.csv', lifecycle=FIXTURE/'order-lifecycle.csv')


class EvaluatorTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=FIXTURE.parent)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.log = self.root/'log.csv'
        self.log.write_bytes((FIXTURE/'log.csv').read_bytes())
        self.manifest = json.loads((FIXTURE/'run-manifest.json').read_text(encoding='utf-8-sig'))
        self.paths = PATHS.copy()

    def calculate(self, evidence=True):
        self.manifest['log_sha256'] = digest(self.log)
        return evaluate(self.log, self.manifest, self.paths if evidence else {})

    def rows(self):
        with self.log.open(encoding='utf-8', newline='') as stream:
            return list(csv.reader(stream))[1:]

    def replace(self, rows):
        with self.log.open('w', encoding='utf-8', newline='') as stream:
            csv.writer(stream).writerows([COLUMNS,*rows])

    def commands(self, change):
        rows = [json.loads(line) for line in PATHS['commands'].read_text(encoding='utf-8').splitlines()]
        change(rows)
        path = self.root/'commands.jsonl'
        path.write_text('\n'.join(map(json.dumps,rows)),encoding='utf-8')
        self.paths['commands'] = path

    def test_full_score_and_repeat(self):
        first = self.calculate()
        self.assertEqual(first, self.calculate())
        self.assertEqual(first['total'],100)
        self.assertEqual(first['criteria']['utility']['tp'],1)
        self.assertEqual(first['criteria']['unobtrusiveness']['repeated_recommendations'],9)

    def test_no_evidence(self):
        result = self.calculate(False)
        self.assertIsNone(result['total'])
        self.assertIsNone(result['subtotal'])
        self.assertTrue(all(c['score'] is None for c in result['criteria'].values()))

    def test_malformed_csv(self):
        invalid = [b'', b'abc\n', b'\xff', (','.join(COLUMNS)+'\n').encode(),
                   (','.join(COLUMNS)+'\n"unterminated').encode(),
                   (','.join(COLUMNS)+'\n2025-12-01 08:00:00,driver,,command,,ba"d,2026-12-02T08:00:00.000Z').encode()]
        for raw in invalid:
            with self.subTest(raw=raw):
                self.log.write_bytes(raw)
                self.assertEqual(self.calculate(False)['validation'],'ERROR')

    def test_multiline_and_escaped_quotes(self):
        rows = self.rows()
        rows[0][5] = 'Раз, "два"\nТри'
        self.replace(rows)
        self.assertEqual(self.calculate(False)['validation'],'PASS')

    def test_invalid_fields_and_chronology(self):
        for index,value in [(0,'invalid'),(1,'unknown'),(2,'1.2'),(3,'command'),(4,'-1'),(5,''),(6,'2026-12-02T07:00:00.000Z')]:
            with self.subTest(index=index):
                self.log.write_bytes((FIXTURE/'log.csv').read_bytes())
                rows = self.rows()
                rows[1][index] = value
                self.replace(rows)
                self.assertEqual(self.calculate(False)['validation'],'ERROR')

    def test_duplicate(self):
        rows = self.rows()
        rows.insert(1,rows[0])
        self.replace(rows)
        self.assertEqual(self.calculate(False)['issue_counts']['WARNING'],1)

    def test_speed_brackets_and_even_median(self):
        values = {0:20,1000:20,1001:16,1500:16,1501:12,2000:12,2001:6,3000:6,3001:0}
        for delay, expected in values.items():
            with self.subTest(delay=delay):
                self.assertEqual(speed(delay),expected)
        self.assertEqual(stat(Counter([200,400,700,900]))['median'],550)
        self.assertEqual(stat(Counter([200,400,700,900]))['p99'],900)

    def test_command_mismatches(self):
        def modify(rows):
            rows[0]['observed_action'] = 'decline'
            rows[1]['observed_parameters'] = {'order_id':'102'}
            rows[2]['observed_parameters'] = {'order_id':'101','bid':501}
            rows[3]['attempts'] = 2
            rows[4]['clarification_observed'] = True
            rows[5]['observed_final_state'] = {'stage':'offer'}
        self.commands(modify)
        self.assertEqual(self.calculate()['criteria']['understanding']['score'],8)
        self.commands(lambda rows:[r.update(attempts=2) for r in rows])
        self.assertEqual(self.calculate()['criteria']['understanding']['score'],0)
        self.commands(lambda rows: rows[0].pop('observed_final_state'))
        self.assertIsNone(self.calculate()['total'])

    def test_timing_and_lifecycle_absence(self):
        self.paths.pop('lifecycle')
        result = self.calculate()['criteria']['speed']
        self.assertEqual(result['base'],20)
        self.assertIsNone(result['score'])
        self.paths.pop('timing')
        self.assertEqual(self.calculate()['criteria']['speed']['missing_pairs'],10)

    def test_real_csv_pairs_are_diagnostic_without_acoustic_evidence(self):
        self.manifest['origin'] = 'internal'
        report = self.calculate()['criteria']['speed']
        self.assertEqual(report['diagnostic_real_ts']['n'], 10)
        self.assertEqual(report['status'], 'NOT_EVALUABLE')
        path = self.root/'acoustic.csv'
        # Two channels share a 1 kHz sample clock. An unrelated cue is excluded from annotation.
        driver_channel = [0] * 800 + [2500] * 200 + [0] * 1800
        reply_channel = [0] * 1200 + [500] * 20 + [0] * 1281 + [2500] * 299
        speech_end = max(i for i, sample in enumerate(driver_channel) if sample > 1000) + 1
        answer_start = next(i for i, sample in enumerate(reply_channel) if sample > 1000)
        with path.open('w', encoding='utf-8', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(('session_id', 'driver_row', 'assistant_row', 'speech_end_ms', 'answer_start_ms', 'evidence'))
            for row in range(1, 21, 2):
                writer.writerow(('demo', row, row+1, speech_end, answer_start, 'synthetic cue fixture'))
        self.paths['acoustic'] = path
        acoustic = self.calculate()['criteria']['speed']
        self.assertEqual((acoustic['median'], acoustic['score']), (1501, 12))

    def test_late_unique_order(self):
        path = self.root/'life.csv'
        path.write_text(PATHS['lifecycle'].read_text().replace(',1,',',0,'),encoding='utf-8')
        self.paths['lifecycle'] = path
        self.assertEqual(self.calculate()['criteria']['speed']['score'],18)

    def test_phrase_thresholds(self):
        for words, penalty in [(12,0),(13,5),(20,5),(21,10)]:
            with self.subTest(words=words):
                rows = self.rows()
                for row in rows[1::2]:
                    row[5] = ' '.join(['по-русски']*(words-1)+['500!'])
                self.replace(rows)
                self.assertEqual(self.calculate()['criteria']['unobtrusiveness']['word_penalty'],penalty)

    def test_zero_total_with_penalty_floor(self):
        rows = self.rows()
        labels = ['session_id,order_id,useful','demo,999,1']
        for index,row in enumerate(rows[1::2],101):
            row[2] = str(index)
            row[5] = ' '.join(['слово']*21)
            row[6] = row[6].replace(':00.750Z',':04.000Z')
            labels.append(f'demo,{index},0')
        self.replace(rows)
        path = self.root/'labels.csv'
        path.write_text('\n'.join(labels),encoding='utf-8')
        self.paths.update(labels=path,lifecycle=None)
        self.commands(lambda rows:[r.update(attempts=2) for r in rows])
        self.assertEqual(self.calculate()['total'],0)

    def test_session_and_hash_mismatch(self):
        self.manifest['session_id'] = 'different'
        with self.assertRaisesRegex(ValueError,'session mismatch'):
            self.calculate()
        self.manifest['log_sha256'] = 'wrong'
        with self.assertRaisesRegex(ValueError,'hash mismatch'):
            evaluate(self.log,self.manifest,self.paths)

    def test_official_utility_example(self):
        rows = self.rows()
        for index, row in enumerate(rows[1::2]):
            row[2:4] = [str(101+index), 'recommend'] if index < 8 else ['', 'info']
        self.replace(rows)
        path = self.root/'labels.csv'
        path.write_text('session_id,order_id,useful\n' + '\n'.join(
            f'demo,{order},{int(order not in (107,108))}' for order in range(101,113)))
        self.paths.update(labels=path,lifecycle=None)
        utility = self.calculate()['criteria']['utility']
        self.assertEqual((utility['tp'],utility['fp'],utility['fn'],utility['score']),(6,2,4,27))

    def test_no_assistant_speech(self):
        self.replace(self.rows()[::2])
        report = self.calculate(False)
        self.assertEqual(report['criteria']['unobtrusiveness']['score'],20)
        self.assertIsNone(report['criteria']['unobtrusiveness']['mean'])
        self.assertIsNone(report['criteria']['speed']['score'])

    def test_timing_must_reference_correct_speaker(self):
        path = self.root/'timing.csv'
        path.write_text('session_id,driver_row,assistant_row\ndemo,1,3\n')
        self.paths['timing'] = path
        with self.assertRaisesRegex(ValueError, 'subsequent assistant'):
            self.calculate()
