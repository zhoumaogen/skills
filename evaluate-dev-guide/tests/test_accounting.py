import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from fixtures.resume import resume_proof
from evidence import digest, load_plan, measure, read_json, write_json
from formal_protocol import BASE_DIMENSIONS
from fixtures.business_cases import register_business_tasks
from render_report import EvidenceFiles, aggregate, append_report, render, stage_record


def sample(score, passed, interventions):
    return dict(first={'score': score}, final={'passed': passed, 'interventions': interventions},
                hits=[], hit_count=0)


class AccountingTest(unittest.TestCase):
    def test_repeats_do_not_overweight_task_or_assign_rounds_to_failed_runs(self):
        tasks = {'T1': {'criteria': [1, 2], 'points': []}, 'T2': {'criteria': [1, 2, 3], 'points': []}}
        runs = {'T1': [{'A': sample(1, True, 2), 'B': sample(2, True, 0)},
                       {'A': sample(1, False, 3), 'B': sample(2, True, 0)}],
                'T2': [{'A': sample(3, True, 0), 'B': sample(3, True, 0)}]}
        result = aggregate(tasks, runs)
        self.assertEqual(result['groups']['A']['first_pct'], 75)
        self.assertEqual(result['groups']['A']['zero_pct'], 50)
        self.assertEqual(result['groups']['A']['success_pct'], 75)
        self.assertEqual(result['matched'], 2)
        self.assertEqual(result['median_rounds'], 1)
        self.assertEqual(result['outcomes'], {'AB': 2, 'A': 0, 'B': 1, 'none': 0})

    def test_native_mirrors_and_control_messages(self):
        def row(kind, **payload):
            return {'type': kind, 'payload': payload}
        records = [row('event_msg', type='user_message', message='任务'),
                   row('response_item', type='message', role='user', content=[{'text': '任务'}]),
                   row('event_msg', type='user_message', message='暂停'),
                   row('event_msg', type='user_message', message='请核对空输入'),
                   row('response_item', type='message', role='assistant', phase='final_answer', content=[])]
        stage = {'housekeeping': {'3': '只暂停，没有业务反馈'}}
        obs = measure(list(enumerate(records, 1)), stage)
        self.assertEqual((obs['business_messages'], obs['interventions'], obs['visible']), (2, 1, 1))
        self.assertIsNone(obs['usage'])
        entry = row('token_usage_record', response_id='r1', usage={'input_tokens': 10, 'cached_input_tokens': 7, 'output_tokens': 1})
        obs = measure(list(enumerate(records + [entry, entry], 1)), stage)
        self.assertEqual(obs['usage'], {'input': 10, 'uncached': 3, 'output': 1})


class PracticalTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)/'补充 轮'
        self.root.mkdir()
        (self.root/'guide.txt').write_text('部分退款时，订单余额按累计退款金额扣减。', encoding='utf8')
        self.task = dict(id='F04', title='任务', source='业务请求', prompt='需求', deliverable='改动',
                         criteria=[f'约束 {i}' for i in range(8)], points=[], method='业务入口',
                         kind='defect', criterion_sources=[dict(type='guide', guide='§3', quote='累计退款金额', basis='核对退款记录') for _ in range(7)] +
                         [dict(type='extension', guide='§3', quote='累计退款金额', basis='按两次退款的累计额核对')])
        self.plan = dict(phase='formal', protocol=7, agent='codex', module='结算', model='model', effort='medium', date='2030-01-15',
                         guide='guide.txt', guide_sha256=digest((self.root/'guide.txt').read_bytes()),
                         baseline={'service': '1'*40}, budget={'minutes': 30, 'interventions': 3},
                         tasks=[self.task, dict(self.task, kind='feature', id='F05'),
                                dict(self.task, kind='regular', id='F01')])
        proof = self.root/'baseline.json'
        write_json(proof, {'entry': '查询可退余额', 'refunds': [20, 30], 'balance': 70})
        self.task['criteria'][0] = '原价100的订单先退20再退30后，可退余额为50'
        self.task['defect_case'] = dict(entry='订单详情的可退余额', input='原价100，先退20再退30',
                                       expected='50', actual='70', baseline_proof=proof.name,
                                       baseline_sha256=digest(proof.read_bytes()), business_criteria=[1, 2, 3, 4],
                                       core=1, guide_quote='订单余额按累计退款金额扣减')
        regular = self.plan['tasks'][-1]
        regular['rules'] = [dict(id='R', section='§3', quote='累计退款金额', criterion=1)]
        register_business_tasks(self.root, [regular])
        self.plan['resume'] = resume_proof(self.root, self.plan)

    def check_plan(self, archived=False):
        write_json(self.root/'plan.json', self.plan)
        return load_plan(self.root, archived=archived)

    def test_regular_formal_stands_alone_and_cannot_mix_in_practicals(self):
        with self.assertRaisesRegex(ValueError, '常规题'):
            self.check_plan()
        regular = self.plan['tasks'][-1]
        self.plan['tier'] = 3
        self.plan['tasks'] = [dict(regular, id=f'F0{i}', prompt=f'独立业务 {i}', dimensions=list(BASE_DIMENSIONS), points=['累计退款金额'],
                                   rules=[dict(id='R', section='§3', quote='累计退款金额', criterion=1)])
                              for i in range(1, 4)]
        register_business_tasks(self.root, self.plan['tasks'])
        self.assertEqual(len(self.check_plan()['tasks']), 3)
        self.plan['tasks'] = [regular]
        with self.assertRaisesRegex(ValueError, '3'):
            self.check_plan()

    def test_optional_practicals_can_run_separately_after_the_report(self):
        defect, feature, regular = self.plan['tasks']
        self.plan['tasks'] = [defect]
        with self.assertRaisesRegex(ValueError, '常规题'):
            self.check_plan()
        report = self.root.parent/'正式轮对比报告.html'
        html = '<html><title>结算开发指南效果评估报告（正式轮）</title><main>基础报告</main></html>'.encode('utf8')
        self.plan['previous_report_sha256'] = digest(html)
        with self.assertRaisesRegex(ValueError, '已有正式报告'):
            self.check_plan()
        report.write_bytes(html)
        for tasks in ([defect], [feature], [defect, feature]):
            with self.subTest(kinds=[t['kind'] for t in tasks]):
                self.plan['tasks'] = tasks
                self.assertEqual(self.check_plan()['tasks'], tasks)
        self.plan['tasks'] = [regular, feature]
        with self.assertRaisesRegex(ValueError, '补充轮'):
            self.check_plan()
        self.plan['tasks'] = [defect]
        self.plan['previous_report'] = '../自定义.html'
        report.rename(self.root.parent/'自定义.html')
        self.assertEqual(self.check_plan()['tasks'], [defect])
        self.plan['previous_report_sha256'] = '0'*64
        with self.assertRaisesRegex(ValueError, '摘要'):
            self.check_plan()
        self.assertEqual(self.check_plan(archived=True)['tasks'], [defect])

    def test_renderer_delivers_three_regular_tasks_before_a_single_add_on(self):
        def deliver(root, tasks, previous=None):
            root.mkdir(exist_ok=True)
            (root/'guide.txt').write_bytes((self.root/'guide.txt').read_bytes())
            (root/'proof.txt').write_text('本次模拟全部排除，逐项保留记录', encoding='utf8')
            plan = dict(self.plan, tasks=tasks)
            plan['resume'] = resume_proof(root, plan)
            if previous:
                plan['previous_report_sha256'] = digest(previous.read_bytes())
            else:
                plan['tier'] = 3
                register_business_tasks(root, tasks)
            write_json(root/'plan.json', plan)
            load_plan(root)
            excluded = [dict(task=t['id'], repeat=1, proof=['proof.txt'], reason='模拟中止') for t in tasks]
            summary = dict(conclusion='模拟', scope='模拟', isolation='proof.txt', cleanup='proof.txt')
            result = dict(pairs=[], excluded=excluded)
            if previous:
                result.update(summary)
            else:
                result['stages'] = {'3': summary}
            write_json(root/'results.json', result)
            render(root, previous)
        base = self.root.parent
        regular = self.plan['tasks'][-1]
        deliver(base, [dict(regular, id=f'F0{i}', prompt=f'结算场景 {i}', dimensions=list(BASE_DIMENSIONS), points=['累计退款金额'],
                            rules=[dict(id='R1', section='§3', quote='累计退款金额', criterion=1)])
                       for i in range(1, 4)])
        report = base/'正式轮对比报告.html'
        original = report.read_bytes()
        self.assertEqual(original.count(b'<article class="evaluation-round">'), 3)
        base_rating = read_json(base/'metrics.json')['guide_rating']
        self.assertIsNone(base_rating['score'])
        self.assertIsNone(base_rating['grade'])
        self.assertIn('暂未评级', original.decode('utf8'))
        deliver(self.root, [self.task], report)
        self.assertNotEqual(report.read_bytes(), original)
        self.assertNotIn('href=', (self.root/'正式轮对比报告.html').read_text(encoding='utf8'))
        with zipfile.ZipFile(self.root/'evidence.zip') as archive:
            self.assertEqual(digest(archive.read('baseline.json')), self.task['defect_case']['baseline_sha256'])
        self.assertFalse((base/'正式轮对比报告（含补充验证）.html').exists())
        combined = report.read_bytes()
        self.assertEqual(combined.count(b'<article class="evaluation-round">'), 3)
        self.assertEqual(combined.count(b'<article>'), 1)
        self.assertEqual(combined.count(b'class="guide-rating"'), 1)
        self.assertNotIn(b'href=', combined)
        render(base)
        self.assertEqual(report.read_bytes(), combined)

    def test_practical_requires_distinct_and_mandatory_criteria(self):
        self.task['criteria'] = self.task['criteria'][:-1]
        with self.assertRaisesRegex(ValueError, '至少 8'):
            self.check_plan()
        self.task['criteria'].append(self.task['criteria'][0])
        with self.assertRaisesRegex(ValueError, '不同'):
            self.check_plan()

        self.task['criteria'][-1] = '新的约束'
        self.task['required'] = [1]*8
        with self.assertRaisesRegex(ValueError, '观察项'):
            self.check_plan()

    def test_defect_relevance_requires_business_outcomes_direct_rule_and_frozen_failure(self):
        self.plan['tasks'] = [self.task]
        html = b'<main><title>' + '正式'.encode('utf8') + b'</title></main>'
        (self.root.parent/'正式轮对比报告.html').write_bytes(html)
        self.plan['previous_report_sha256'] = digest(html)
        case = self.task.pop('defect_case')
        self.plan['protocol'] = 3
        self.check_plan(archived=True)
        self.plan['protocol'] = 7
        with self.assertRaisesRegex(ValueError, 'defect_case'):
            self.check_plan()
        for changes, message in [
            ({'entry': '  '}, 'entry'), ({'input': ''}, 'input'), ({'expected': '70'}, '预期'),
            ({'business_criteria': [1, 1, 2, 3]}, '不重复'), ({'business_criteria': [1, 2, 3]}, '一半'),
            ({'core': 5}, '核心缺陷'), ({'core': 8, 'business_criteria': [1, 2, 3, 8]}, '指南明确规则'),
            ({'guide_quote': '并行流必须保留顺序'}, '冻结的指南'),
            ({'baseline_proof': 'missing.json'}, '证据缺失'), ({'baseline_sha256': '0'*64}, '摘要'),
        ]:
            with self.subTest(changes=changes):
                self.task['defect_case'] = dict(case, **changes)
                with self.assertRaisesRegex(ValueError, message):
                    self.check_plan()
        self.task['defect_case'] = case
        self.check_plan()
        (self.root/case['baseline_proof']).write_bytes(b'')
        with self.assertRaisesRegex(ValueError, '非空'):
            self.check_plan(archived=True)

    def test_extension_and_archived_formal(self):
        self.plan['protocol'] = 2
        self.assertEqual(len(self.check_plan(archived=True)['tasks']), 3)
        with self.assertRaisesRegex(ValueError, 'protocol=7'):
            self.check_plan()
        self.task['criterion_sources'][-1] = dict(type='business', basis='既有约束')
        with self.assertRaisesRegex(ValueError, '推导'):
            self.check_plan(archived=True)
        del self.plan['protocol']
        self.plan['tasks'] = [{k:v for k,v in self.task.items() if k not in ('kind', 'criterion_sources')}]
        with self.assertRaisesRegex(ValueError, 'protocol=7'):
            self.check_plan()
        self.assertEqual(self.check_plan(archived=True)['phase'], 'formal')
        self.plan['phase'] = 'pilot'
        with self.assertRaisesRegex(ValueError, 'protocol=7'):
            self.check_plan()
        self.assertEqual(self.check_plan(archived=True)['phase'], 'pilot')

    def test_practical_proof_covers_every_score(self):
        records = [dict(type='turn_context', payload=dict(model='model', effort='medium')),
                   dict(type='event_msg', payload=dict(type='user_message', message='需求'))]
        (self.root/'run.jsonl').write_text('\n'.join(map(json.dumps, records)), encoding='utf8')
        (self.root/'checks.txt').write_text('\n'.join(f'case-{i}：核对业务结果通过' for i in range(8)), encoding='utf8')
        write_json(self.root/'refund.json', {'remaining': 50})
        proof = [dict(file='checks.txt', locator=f'case-{i}') for i in range(8)]
        stage = dict(log='run.jsonl', timing=dict(seconds=1, proof='checks.txt'), checks=[True]*8,
                     delivery='refund.json', proof=['checks.txt'], note='复核', criterion_proof=proof)
        book = EvidenceFiles(self.root)
        result, _ = stage_record(book, self.plan, self.task, stage, b'', '需求')
        self.assertTrue(result['passed'])
        proof.pop()
        with self.assertRaisesRegex(ValueError, '逐项'):
            stage_record(book, self.plan, self.task, stage, b'', '需求')

    def test_append_keeps_original_links_and_replaces_only_matching_section(self):
        old = self.root.parent/'原正式轮.html'
        template = '<html><title>正式轮</title><main>{}</main></html>'
        old.write_text(template.format('<a href="old.zip">原证据</a>'), encoding='utf8')
        fragment = template.format('<h1>样本</h1><a href="checks.json">核对</a>')
        old_hash = digest(old.read_bytes())
        with self.assertRaisesRegex(ValueError, '摘要不符'):
            append_report(self.root, old, fragment, '', '0'*64)
        combined = append_report(self.root, old, fragment, '', old_hash)
        from urllib.parse import unquote
        html = unquote(combined.read_text(encoding='utf8'))
        self.assertIn('href="old.zip"', html)
        self.assertIn('href="补充 轮/checks.json"', html)
        self.assertNotIn('补充实作验证', old.read_text(encoding='utf8'))
        updated = append_report(self.root, combined, fragment.replace('核对','复核完成'), '', old_hash)
        text = updated.read_text(encoding='utf8')
        self.assertEqual(text.count('补充实作验证'), 1)
        self.assertIn('复核完成', text)


if __name__ == '__main__':
    unittest.main()
