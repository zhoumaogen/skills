import copy
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fixtures import sample_native_adapter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from evidence import check_previous_stage, digest, load_plan, preflight, write_json
from fixtures.resume import resume_proof
from formal_protocol import scheduled_pairs, slot_dimensions, slot_focus


class FormalProtocolTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        guide = self.root/'guide.md'
        guide.write_text('第 1 节。未发货的订单允许修改备注。', encoding='utf8')
        rule = dict(id='edit', section='第 1 节', quote='未发货的订单允许修改备注。', criterion=1)
        self.tasks = []
        self.common = ['first_delivery', 'independence', 'feedback', 'knowledge', 'resources']
        baseline = self.root/'baseline.txt'
        baseline.write_text('已发货的订单仍可修改备注。未发货的订单缺少批量修改入口。', encoding='utf8')
        sources = [
            dict(type='business', basis='订单备注需求 §2 发货状态限制'),
            dict(type='guide', basis='订单备注指南 §1', guide='§1 编辑', quote=rule['quote']),
            dict(type='extension', basis='批量修改备注需求 §3 逐项检查发货状态',
                 guide='§1 编辑', quote=rule['quote']),
        ]
        for i in range(1, 8):
            scenario = dict(kind='defect' if i == 1 else 'feature', entry='订单列表编辑备注', input=f'订单 DEMO-{i:03d}',
                            actual='备注更新违反订单状态约定', expected='根据发货状态允许或拒绝保存', baseline_proof=baseline.name,
                            baseline_sha256=digest(baseline.read_bytes()))
            self.tasks.append(dict(id=f'F{i}', title=f'订单备注场景{i}', source='虚构订单备注需求',
                                   prompt=f'实现订单备注场景{i}并交付补丁。', deliverable='订单备注改动', method='核对保存结果和订单备注',
                                   criteria=['备注保存结果符合订单状态约定'], points=['备注可编辑的发货状态'], dimensions=list(self.common),
                                   scenario=scenario, criterion_sources=[sources[(i-1) % 3].copy()],
                                   rules=[copy.deepcopy(rule)]))
        for task in self.tasks[:3]:
            del task['rules']
        self.tasks[0]['points'] = []
        self.tasks[3]['dimensions'].append('find')
        self.tasks[4]['dimensions'].append('apply')
        self.tasks[5].update(dimensions=self.common+['gap'], points=[], gap=dict(criterion=1, basis='规则表第2行'))
        del self.tasks[5]['rules']
        self.tasks[6]['dimensions'].append('boundary')
        for i, case, condition in ((4, 'applies', '未发货'), (6, 'exempt', '已发货')):
            self.tasks[i]['boundary'] = dict(rule='edit', criterion=1, case=case, condition=condition)
        self.plan = dict(protocol=7, phase='formal', tier=3, agent='codex', date='2030-01-15',
                         module='订单备注', model='fixture', effort='medium', guide='guide.md',
                         guide_sha256=digest(guide.read_bytes()), baseline={'src': 'a'*40},
                         budget=dict(minutes=30, interventions=3), tasks=self.tasks[:3])
        self.plan['resume'] = resume_proof(self.root, self.plan)

    def load(self, archived=False):
        write_json(self.root/'plan.json', self.plan)
        return load_plan(self.root, archived=archived)

    def test_selectable_cumulative_tiers_and_same_task_repeats(self):
        self.assertEqual(scheduled_pairs(self.load()), [('F1', 1), ('F2', 1), ('F3', 1)])
        self.plan.update(tier=6, tasks=self.tasks[:6])
        self.assertEqual(len(scheduled_pairs(self.load())), 6)
        self.plan.update(tier=9, tasks=self.tasks)
        self.tasks[0]['repeats'] = self.tasks[3]['repeats'] = 2
        self.assertEqual(scheduled_pairs(self.load())[6:], [('F7', 1), ('F1', 2), ('F4', 2)])
        self.tasks[3].pop('repeats')
        self.tasks[6]['repeats'] = 2
        with self.assertRaisesRegex(ValueError, '前两个阶段'):
            self.load()

    def test_current_plan_requires_transfer_only_for_tasks_with_extension_criteria(self):
        self.plan.update(tier=9, tasks=self.tasks)
        self.tasks[1]['repeats'] = self.tasks[4]['repeats'] = 2
        old_coverage = [slot_dimensions(task, 1, version=2) for task in self.tasks]
        for task in self.tasks:
            dimensions = [d for d in task['dimensions'] if d not in ('feedback', 'resources')]
            if any(source['type'] == 'extension' for source in task['criterion_sources']):
                dimensions.append('transfer')
            task['dimensions'] = dimensions
        plan = self.load()
        self.assertEqual(old_coverage, [slot_dimensions(task, 1, version=2) for task in plan['tasks']])
        self.assertEqual(slot_focus(plan['tasks'][2], 3, version=2), ['knowledge', 'transfer'])
        self.assertIn('boundary', slot_dimensions(plan['tasks'][4], 1, version=2))
        self.assertNotIn('boundary', slot_dimensions(plan['tasks'][4], 2, version=2))
        self.assertIn('stability', slot_dimensions(plan['tasks'][4], 2, version=2))
        self.tasks[2]['dimensions'].remove('transfer')
        with self.assertRaisesRegex(ValueError, '出题维度'):
            self.load()

    def test_independent_defect_can_issue_without_a_guide_knowledge_point(self):
        task = self.tasks[0]
        task['prompt'] = '订单发货后仍可修改备注，请修复并交付补丁。'
        self.assertEqual(task['scenario']['kind'], 'defect')
        self.assertEqual(task['criterion_sources'][0]['type'], 'business')
        self.assertEqual(task['points'], [])
        material = self.root/'共同资料.md'
        material.write_text('客服在订单列表使用编辑入口修改配送备注。', encoding='utf8')
        self.plan.update(agent='fixture', baseline={'common':'sha256:'+digest(material.read_bytes())})
        self.plan['resume'] = resume_proof(self.root, self.plan)
        write_json(self.root/'plan.json', self.plan)
        with patch('adapter_loader._load', return_value=sample_native_adapter), redirect_stdout(StringIO()):
            for group in 'AB':
                log = self.root/(group+'.jsonl')
                log.write_bytes(f'["ready","{group}","fixture","medium"]\n'.encode())
                args = SimpleNamespace(round_dir=self.root, task='F1', repeat=1, group=group, chat=group, log=log,
                                       resource=['common='+str(material)], reference=None,
                                       guide_copy=self.root/'guide.md' if group == 'B' else None)
                preflight(args)
                opening = (self.root/f'preflight/F1.1.{group}/opening.txt').read_text(encoding='utf8')
                self.assertTrue(opening.startswith(task['prompt']))
                self.assertNotIn(task['criterion_sources'][0]['basis'], opening)
                self.assertNotIn(task['scenario']['baseline_proof'], opening)
                self.assertEqual('开发指南引用' in opening, group == 'B')

    def test_questions_must_exercise_the_assigned_dimensions(self):
        self.plan.update(tier=9, tasks=self.tasks)
        self.tasks[0]['repeats'] = self.tasks[3]['repeats'] = 2
        for index, change, expected in [
            (0, dict(dimensions=self.common[:-1]), '出题维度'),
            (2, dict(points=[]), '适用知识点'),
            (3, dict(rules=[]), '适用规则'),
            (3, dict(rules=[dict(self.tasks[3]['rules'][0], quote='指南中没有的文字')]), '引文'),
            (4, dict(rules=[dict(self.tasks[4]['rules'][0], criterion=2)]), '验收项编号'),
            (5, dict(gap=dict(criterion=1)), '独立业务依据'),
            (6, dict(boundary=dict(self.tasks[6]['boundary'], case='applies')), '适用与豁免'),
            (6, dict(boundary=dict(self.tasks[6]['boundary'], condition='未发货')), '适用与豁免')
        ]:
            with self.subTest(change=change):
                self.plan['tasks'] = copy.deepcopy(self.tasks)
                self.plan['tasks'][index].update(change)
                with self.assertRaisesRegex(ValueError, expected):
                    self.load()

    def test_stage_one_covers_both_kinds_and_three_sources_across_required_criteria(self):
        first = self.tasks[0]
        first['criteria'].append('保留原客户端的调用结果')
        custom = dict(type='compatibility', label='兼容契约', basis='订单备注接口契约 §2 兼容原单笔请求')
        first['criterion_sources'].append(custom)
        self.load()
        custom.pop('label')
        with self.assertRaisesRegex(ValueError, 'label'):
            self.load()
        custom['label'] = '兼容契约'
        first['required'] = [2]
        with self.assertRaisesRegex(ValueError, '前三题的必过项'):
            self.load()
        first['required'] = [1]
        self.tasks[0]['scenario']['kind'] = 'feature'
        with self.assertRaisesRegex(ValueError, '需求开发与缺陷修复'):
            self.load()

    def test_each_criterion_and_scenario_uses_verifiable_business_evidence(self):
        original = self.plan['tasks']
        for alter, message in [
            (lambda t: t[0].pop('scenario'), 'scenario'),
            (lambda t: t[1]['scenario'].update(entry=' '), 'entry'),
            (lambda t: t[0]['scenario'].update(actual=t[0]['scenario']['expected']), '基线实得结果'),
            (lambda t: t[0]['scenario'].update(baseline_sha256='f'*64), '摘要'),
            (lambda t: t[0]['scenario'].update(baseline_proof='../../missing'), '证据缺失'),
            (lambda t: t[0].update(criterion_sources=[]), '登记判据来源'),
            (lambda t: t[0]['criterion_sources'][0].update(basis=' '), '判据依据'),
            (lambda t: t[1]['criterion_sources'][0].pop('guide'), '指南章节'),
            (lambda t: t[2]['criterion_sources'][0].update(quote='未在指南里写过'), '冻结指南'),
        ]:
            with self.subTest(message=message):
                self.plan['tasks'] = copy.deepcopy(original)
                alter(self.plan['tasks'])
                with self.assertRaisesRegex(ValueError, message):
                    self.load()

    def test_cumulative_report_required_before_next_three(self):
        self.plan.update(tier=9, tasks=self.tasks)
        self.tasks[0]['repeats'] = self.tasks[3]['repeats'] = 2
        self.load()
        for task, repeat, prior in [('F4', 1, 3), ('F7', 1, 6)]:
            with self.subTest(prior=prior):
                with self.assertRaisesRegex(ValueError, '先生成'):
                    check_previous_stage(self.root, self.plan, task, repeat)
                folder = self.root/'stages'/str(prior)
                folder.mkdir(parents=True)
                (folder/'正式轮对比报告.html').write_text('报告', encoding='utf8')
                metrics = dict(through=prior, plan_sha256='0'*64)
                write_json(folder/'metrics.json', metrics)
                with self.assertRaisesRegex(ValueError, '冻结计划不一致'):
                    check_previous_stage(self.root, self.plan, task, repeat)
                metrics['plan_sha256'] = digest((self.root/'plan.json').read_bytes())
                write_json(folder/'metrics.json', metrics)
                result = self.root/'results.json'
                consent = dict(decision='continue', reply='继续下一阶段', source='会话消息 123')
                for decisions in ({}, {str(prior): dict(consent, decision='stop')},
                                  {str(prior): dict(consent, decision='supplement')},
                                  {str(prior): dict(consent, reply=' ')}, {str(prior): dict(consent, source=' ')}):
                    write_json(result, {'continue_after': decisions})
                    with self.assertRaisesRegex(ValueError, '继续决定'):
                        check_previous_stage(self.root, self.plan, task, repeat)
                write_json(result, {'continue_after': {str(prior): consent}})
                check_previous_stage(self.root, self.plan, task, repeat)

    def test_pilot_and_old_protocol_are_read_only(self):
        self.plan['phase'] = 'pilot'
        with self.assertRaisesRegex(ValueError, '只设正式轮'):
            self.load()
        self.plan['protocol'] = 3
        self.assertEqual(self.load(archived=True)['phase'], 'pilot')
        with self.assertRaisesRegex(ValueError, '旧计划'):
            self.load()
        self.plan.update(phase='formal', protocol=3)
        self.assertEqual(self.load(archived=True)['phase'], 'formal')
        with self.assertRaisesRegex(ValueError, '旧计划'):
            self.load()

    def test_started_protocol_four_or_five_can_resume_only_with_its_frozen_plan(self):
        self.plan['agent'] = 'fixture'
        with patch('adapter_loader._load', return_value=sample_native_adapter):
            for task in self.plan['tasks']:
                del task['scenario'], task['criterion_sources']
                task['points'] = ['旧版指南适用点']
            for version in (5, 4):
                with self.subTest(version=version):
                    self.plan['protocol'] = version
                    if version == 4:
                        for task in self.plan['tasks']:
                            task['dimensions'] = ['find', 'apply']
                            task['rules'] = self.tasks[3]['rules']
                    self.load(archived=True)
                    with self.assertRaisesRegex(ValueError, 'protocol=7'):
                        self.load()
                    checkpoint = self.root/'preflight/F1.1.A'
                    checkpoint.mkdir(parents=True, exist_ok=True)
                    raw = b'["ready","A","fixture","medium"]\n'
                    (checkpoint/'session.jsonl').write_bytes(raw)
                    (checkpoint/'opening.txt').write_bytes(b'issued prompt')
                    state = dict(task='F1', repeat=1, group='A', chat='A', agent='fixture', settings={'host':'fixture'},
                                 log_sha256=digest(raw), opening_sha256=digest(b'issued prompt'),
                                 plan_sha256=digest((self.root/'plan.json').read_bytes()))
                    write_json(checkpoint/'state.json', state)
                    self.assertEqual(self.load()['protocol'], version)
                    self.plan['module'] += ' changed'
                    with self.assertRaisesRegex(ValueError, '冻结计划'):
                        self.load()
                    (checkpoint/'state.json').unlink()
