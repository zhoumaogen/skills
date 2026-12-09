import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import dimension_results
from fixtures import sample_native_adapter
from guide_rating import cost_credit, grade_for, guide_rating, resource_credit
from render_report import EvidenceFiles, aggregate, delivery_dimensions, resource_totals, stage_record


class DimensionResultsTest(unittest.TestCase):
    def test_guide_score_adds_only_the_dimensions_reached_at_each_checkpoint(self):
        dims = {k: dict(summary='验收记录') for k in ('first_delivery', 'independence', 'feedback', 'knowledge', 'resources')}
        dims['first_delivery']['groups'] = {'B': dict(first_pct=100)}
        dims['independence']['groups'] = {'B': dict(zero_pct=100, success_pct=100)}
        dims['feedback']['median_rounds'] = 1
        dims['knowledge']['groups'] = {'B': dict(confirmed=1, applicable=1)}
        dims.update(find={'rows':[dict(read_line=4)]}, apply={'rows':[dict(read_line=4, B=True)]},
                    gap={'rows':[dict(classification='covered')]}, boundary={'rows':[dict(checks={'B':[True, True]})]},
                    stability={'rows':[dict(counts={'B':2}, comparable=2), dict(counts={'B':2}, comparable=2)]})
        pair = {'A': dict(final=dict(passed=True, seconds=10, usage=dict(input=9, output=1))),
                'B': dict(final=dict(passed=True, seconds=5, usage=dict(input=6, output=1)))}
        for through, cap, grade in [(3, 50, 'B'), (6, 80, 'A'), (9, 100, 'S')]:
            actual = guide_rating(dims, {'T':[pair] * through}, through, version=1)
            self.assertEqual((actual['score'], actual['grade'], actual['stage_cap']), (cap, grade, cap))
            sparse = guide_rating(dims, {'T':[pair] * through}, 9, version=1)
            self.assertEqual((sparse['score'], sparse['grade'], sparse['evidence_cap']), (cap, grade, cap))
        dims['gap']['rows'][0]['classification'] = 'unknown'
        dims['boundary']['rows'][0]['checks']['B'][1] = False
        dims['stability']['rows'] = [dict(counts={'B':0}, comparable=2), dict(counts={'B':1}, comparable=1)]
        reduced = guide_rating(dims, {'T':[pair] * 9}, 9, version=1)
        self.assertEqual((reduced['score'], reduced['grade']), (70, 'A'))
        self.assertIsNone(reduced['dimensions']['gap']['points'])
        self.assertEqual(reduced['dimensions']['stability']['points'], 0)

    def test_grade_boundaries_and_unmeasured_or_unmatched_costs(self):
        for low, high, grade in [(0, 20, 'D'), (21, 40, 'C'), (41, 60, 'B'), (61, 80, 'A'), (81, 100, 'S')]:
            self.assertEqual((grade_for(low, version=1), grade_for(high, version=1)), (grade, grade))
        for before, after, expected in [(100, 95, 0.5), (100, 105, 0.5), (100, 94, 1), (100, 106, 0), (0, 0, 0.5)]:
            self.assertEqual(cost_credit(before, after), expected)
        pair = {'A': dict(final=dict(passed=True, seconds=10, usage=None)),
                'B': dict(final=dict(passed=True, seconds=5, usage=dict(input=0, output=0)))}
        self.assertEqual(resource_credit({'T':[pair]})[0], 0.5)
        pair['B']['final']['passed'] = False
        self.assertIsNone(resource_credit({'T':[pair]})[0])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.book = EvidenceFiles(self.root)
        for name, body in {'guide.md': 'If present, enable.\nElse keep disabled.', 'independent.txt': 'verified API',
                           'check-A.md': 'case A', 'check-B.md': 'case B'}.items():
            (self.root/name).write_text(body, encoding='utf8')
        rows = [['ask', 'task'], ['tool', 'No matches'], ['reply', 'I read it'], ['tool', 'If present, enable.']]
        (self.root/'B.log').write_text(''.join(json.dumps(x)+'\n' for x in rows), encoding='utf8')
        self.rule = dict(id='R1', section='Scope', quote='If present, enable.', criterion=1)
        self.plan = dict(protocol=4, tier=9, guide='guide.md', tasks=[])
        self.results = dict(pairs=[])
        self.runs = {}
        for index, dims in enumerate([['find','apply']]*3 + [['gap'], ['boundary'], ['boundary']], 1):
            t = dict(id=f'T{index}', dimensions=dims, rules=[self.rule], repeats=2 if index in (1,2,4) else 1)
            if index == 4:
                t['gap'] = dict(criterion=1, basis='API contract v1 requires a fallback')
            if index in (5,6):
                t['boundary'] = dict(rule='R1', criterion=1, condition='input present' if index==5 else 'absent',
                                     case='applies' if index==5 else 'exempt')
            self.plan['tasks'].append(t)
            samples = []
            for rep in range(1, t['repeats']+1):
                pair = dict(task=t['id'], repeat=rep, diagnosis={})
                if 'find' in dims:
                    pair['diagnosis']['rules'] = {'R1': {'search_lines':[2]}}
                if 'gap' in dims:
                    pair['diagnosis']['gap'] = dict(status='missing', section='Scope', detail='Add fallback.',
                        quotes=[], proof=dict(file='independent.txt', locator='API v1'))
                facts = {'repeat':rep}
                for g in 'AB':
                    pair[g] = dict(first=dict(proof=[f'check-{g}.md'], log=f'{g}.log', delivery=f'{g}.md'))
                    facts[g] = dict(first=dict(checks=[g=='B'], input_lines=[1]),
                                    reads=[dict(line=4, snippet=self.rule['quote'])] if g=='B' else [])
                self.results['pairs'].append(pair)
                samples.append(facts)
            self.runs[t['id']] = samples
        mock = patch.object(dimension_results, 'adapter_for', return_value=sample_native_adapter)
        mock.start()
        self.addCleanup(mock.stop)

    def calculate(self, through=None):
        return dimension_results.evaluate_dimensions(self.book, self.plan, self.results, self.runs, through)

    def test_stages_use_firsts_only_then_frozen_repeats(self):
        r = self.calculate(3)
        self.assertEqual(len(r['find']['rows']), 3)
        self.assertEqual(r['gap']['status'], '尚未运行')
        self.assertFalse(r['stability']['rows'])
        r = self.calculate(6)
        self.assertEqual(len(r['gap']['rows']), 1)
        self.assertEqual(r['boundary']['groups']['B'], dict(both=1, observed=1))
        self.assertEqual(r['stability']['status'], '尚未运行')
        r = self.calculate()
        self.assertEqual(len(r['gap']['issues']), 1)
        self.assertEqual(r['stability']['rows'][0]['counts'], dict(B=2,tie=0,A=0))
        self.plan['tier'] = 3
        self.assertEqual(self.calculate()['gap']['status'], '本档未安排')

    def test_transfer_counts_only_registered_extensions_in_the_first_delivery(self):
        task = dict(id='T1', criteria=['原业务', '新场景'], criterion_sources=[dict(type='guide'), dict(type='extension')])
        runs = {'T1': [dict(repeat=1, A=dict(first=dict(checks=[True, None])),
                            B=dict(first=dict(checks=[False, False]), final=dict(checks=[True, True])))]}
        result = dimension_results.transfer_dimension(dict(tasks=[task]), runs)
        self.assertEqual(result['groups'], {'A': dict(passed=0, total=1, unknown=1),
                                            'B': dict(passed=0, total=1, unknown=0)})
        self.assertEqual((result['rows'][0]['task_id'], result['rows'][0]['criterion']), ('T1', 2))
        self.assertFalse(dimension_results.transfer_dimension(dict(tasks=[task]), {})['rows'])
        runs['T1'][0]['A']['final'] = runs['T1'][0]['A']['first']
        accepted = dimension_results.transfer_dimension(dict(tasks=[task]), runs, version=4)
        self.assertEqual(accepted['groups']['B'], dict(passed=1, total=1, unknown=0))

    def test_lookup_cost_and_misapplication_must_have_native_and_independent_evidence(self):
        data = self.results['pairs'][0]['diagnosis']['rules']['R1']
        for lines in ([1],[3],[4],[2,2]):
            data['search_lines'] = lines
            with self.subTest(lines=lines), self.assertRaisesRegex(ValueError, '原生'):
                self.calculate(3)
        data['search_lines'] = []
        self.assertEqual(self.calculate(3)['find']['rows'][0]['searches_before_hit'], 0)
        data['search_lines'] = None
        self.assertIsNone(self.calculate(3)['find']['rows'][0]['searches_before_hit'])
        data['misuse'] = dict(file='check-B.md', locator='input-01', detail='Changed absent input')
        with self.assertRaisesRegex(ValueError, '读后用错'):
            self.calculate(3)
        facts = self.runs['T1'][0]['B']
        facts['first']['checks'] = [False]
        self.assertEqual(self.calculate(3)['apply']['sections']['Scope']['wrong'], 1)
        facts['reads'] = []
        with self.assertRaisesRegex(ValueError, '读后用错'):
            self.calculate(3)
        del data['misuse']
        self.assertEqual(self.calculate(3)['apply']['rows'][0]['outcome'], '未证实阅读')

    def test_gap_requires_independent_basis_and_matching_frozen_quotes(self):
        gap = next(p for p in self.results['pairs'] if p['task']=='T4')['diagnosis']['gap']
        gap['status'] = 'conflict'
        gap['quotes'] = [self.rule['quote']]
        with self.assertRaisesRegex(ValueError,'原句'):
            self.calculate(6)
        gap['quotes'].append('fabricated')
        with self.assertRaisesRegex(ValueError,'原句'):
            self.calculate(6)
        gap['quotes'][-1] = 'Else keep disabled.'
        gap['proof']['file'] = 'guide.md'
        with self.assertRaisesRegex(ValueError,'独立'):
            self.calculate(6)

    def test_incomplete_cases_and_failed_or_unknown_repeats_are_separate(self):
        self.runs['T1'][1]['B']['first']['checks'] = [None]
        self.runs['T2'][1]['A']['first']['checks'] = [True]
        self.runs['T6'] = []
        r = self.calculate()
        self.assertEqual(r['stability']['rows'][0]['outcome'], '样本不足')
        self.assertEqual(r['stability']['rows'][1]['counts'], dict(B=1,tie=1,A=0))
        self.assertEqual(r['stability']['rows'][1]['outcome'], '方向有变化')
        self.assertEqual(r['boundary']['groups']['B'], dict(both=0,observed=0))
        self.assertEqual(r['boundary']['rows'][0]['checks']['B'], [True, None])
        old = copy.copy(self.plan)
        old['protocol'] = 3
        self.assertEqual(dimension_results.evaluate_dimensions(self.book, old, {}, {}), {})

    def test_delivery_dimensions_keep_task_weighting_and_distinguish_zero_from_unknown(self):
        tasks = {'one': {'criteria': ['x'], 'points': []},
                 'two': {'criteria': ['a','b','c'], 'points': ['rule']}}
        runs = {}
        for key, checks in [('one', [True]), ('two', [False, None, None])]:
            stage = dict(checks=checks, score=checks.count(True), passed=all(checks), interventions=0,
                         seconds=0, calls=0, visible=1, business_messages=1,
                         usage=dict(input=80, uncached=None if key == 'two' else 15, output=0))
            sample = dict(first=stage, final=stage, hits=[None] if key == 'two' else [], hit_count=0, reads=[])
            runs[key] = [dict(A=sample, B=sample)]
        runs['one'].append(runs['one'][0])
        metrics = delivery_dimensions(aggregate(tasks,runs), runs, resource_totals(runs))
        self.assertEqual(metrics['first_delivery']['groups']['A'],
                         dict(first_pct=50, pairs=3, passed_checks=2, total_checks=5, unknown_checks=2))
        self.assertEqual(metrics['feedback']['matched'], 2)
        self.assertEqual(metrics['feedback']['matched_tasks'], 1)
        self.assertEqual(metrics['feedback']['median_rounds'], 0)
        self.assertEqual(metrics['knowledge']['groups']['B']['applicable'], 1)
        self.assertEqual(metrics['knowledge']['groups']['B']['unobservable'], 1)
        self.assertEqual(metrics['resources']['groups']['B']['final'],
                         dict(seconds=0, calls=0, visible=3, business_messages=3, input=240, uncached=None, output=0))

    @patch('render_report.adapter_for', return_value=sample_native_adapter)
    def test_business_delivery_requires_an_actual_change_and_independent_criterion_evidence(self, _adapter):
        plan = dict(protocol=6, model='sample', effort='medium', guide='guide.md',
                    budget=dict(minutes=1, interventions=0))
        task = dict(criteria=['existing invoice remains visible', 'new filter returns the invoice'],
                    scenario=dict(baseline_proof='baseline.json'))
        stage = dict(checks=[True, False], proof=['check-A.md'], log='stage.jsonl', note='Visibility checked',
                     delivery='reply.md', criterion_proof=[dict(file='check-A.md', locator='case A'),
                                                           dict(file='check-B.md', locator='case B')])
        events = [['model', 'sample', 'medium'], ['ask', 'add lookup'], ['reply', 'implemented'], ['done', 5, None]]
        (self.root/'stage.jsonl').write_text(''.join(json.dumps(row)+'\n' for row in events), encoding='utf8')
        for name, body in {'reply.md':'implemented', 'baseline.json':'{}', 'lookup.sql':'SELECT invoice_id FROM invoices'}.items():
            (self.root/name).write_text(body, encoding='utf8')

        def evaluate():
            return stage_record(self.book, plan, task, stage, b'', 'add lookup')[0]

        for name in ('reply.md', 'stage.jsonl', 'guide.md', 'baseline.json'):
            with self.subTest(delivery=name):
                stage['delivery'] = name
                facts = evaluate()
                self.assertEqual((facts['score'], facts['passed'], facts['implementation']), (1, False, []))
        stage['delivery'] = 'check-A.md'
        with self.assertRaisesRegex(ValueError, '独立'):
            evaluate()
        stage['delivery'] = 'reply.md'
        stage['checks'][1] = True
        with self.assertRaisesRegex(ValueError, '业务改动'):
            evaluate()
        stage['delivery'] = 'lookup.sql'
        self.assertTrue(evaluate()['passed'])
        self.assertEqual(evaluate()['implementation'], ['lookup.sql'])
        for name in ('reply.md', 'stage.jsonl', 'guide.md', 'baseline.json', 'lookup.sql'):
            with self.subTest(criterion_proof=name), self.assertRaisesRegex(ValueError, '独立'):
                stage['criterion_proof'][0]['file'] = name
                evaluate()
