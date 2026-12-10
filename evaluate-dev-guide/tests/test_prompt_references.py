import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from evidence import READY, digest, preflight, write_json
from fixtures.resume import resume_proof
from formal_protocol import BASE_DIMENSIONS
from fixtures.business_cases import check_snapshot, deliver_config, register_business_tasks
from render_report import EvidenceFiles, start_record


class ReferencePromptTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.rules = self.root / '工程 规程.md'
        self.spec = self.root / '需求 说明.md'
        self.guide = self.root / '开发 指南.md'
        self.rules.write_text(('共同规程全文\n' * 1200), encoding='utf8')
        self.spec.write_text('独属于第一题的详细业务材料', encoding='utf8')
        self.guide.write_text('仅提供给指南组的正文', encoding='utf8')
        task = dict(id='F01', title='退款', source='需求', prompt='核对退款金额并交付结果。',
                    deliverable='核对结果', method='独立计算', criteria=['金额相符'], points=['金额相符'], dimensions=list(BASE_DIMENSIONS),
                    rules=[dict(id='R1', section='§1', quote='仅提供给指南组的正文', criterion=1)])
        self.plan = dict(phase='formal', protocol=7, tier=3, agent='codex', module='订单', model='test', effort='medium',
                         date='2030-01-15', guide=self.guide.name, guide_sha256=digest(self.guide.read_bytes()),
                         instructions='规则', baseline={'规则': 'sha256:' + digest(self.rules.read_bytes())},
                         budget={'minutes': 30, 'interventions': 3},
                         tasks=[dict(task, attachments={'需求': 'sha256:' + digest(self.spec.read_bytes())}),
                                dict(task, id='F02', prompt='核对冲销金额。'), dict(task, id='F03', prompt='核对结算币种。')])
        register_business_tasks(self.root, self.plan['tasks'])
        self.plan['resume'] = resume_proof(self.root, self.plan)

    def opening(self, task, group, resources, resource_refs=()):
        write_json(self.root / 'plan.json', self.plan)
        chat = task + group
        handshake = [('session_meta', {'id': chat}), ('event_msg', {'type': 'task_started'}),
                     ('turn_context', {'model': 'test', 'effort': 'medium'}),
                     ('event_msg', {'type': 'user_message', 'message': READY}),
                     ('response_item', {'type': 'message', 'role': 'assistant', 'content': [{'text': '就绪'}]}),
                     ('event_msg', {'type': 'task_complete'})]
        log = self.root / (chat + '.jsonl')
        log.write_text(''.join(json.dumps({'type': k, 'payload': v}) + '\n' for k, v in handshake), encoding='utf8')
        args = SimpleNamespace(round_dir=self.root, task=task, repeat=1, group=group, chat=chat, log=log,
                               resource=resources, resource_ref=resource_refs,
                               guide_copy=self.guide if group == 'B' else None, reference=None)
        with redirect_stdout(StringIO()):
            preflight(args)
        spec = next(t for t in self.plan['tasks'] if t['id'] == task)
        return start_record(EvidenceFiles(self.root), self.plan, spec, 1, group)[-1]

    def test_long_context_is_referenced_and_scoped_to_task_and_group(self):
        rules = '规则=' + str(self.rules)
        attachment = '需求=' + str(self.spec)
        a = self.opening('F01', 'A', [rules, attachment])
        b = self.opening('F01', 'B', [rules, attachment])
        self.assertEqual(b, a + '\n开发指南引用：[开发指南](<' + self.guide.as_posix() + '>)')
        scope = a.split('\n\n', 1)[1].split('\n共同资料引用：', 1)[0]
        for out_of_scope in ('MEMORY.md', '历史聊天', '原始仓'):
            self.assertIn(out_of_scope, scope)
        self.assertIn('[规则](<' + self.rules.as_posix() + '>)', a)
        self.assertIn('[需求](<' + self.spec.as_posix() + '>)', a)
        self.assertNotIn(self.guide.as_posix(), a)
        for hidden in ('验收底稿', self.plan['tasks'][0]['scenario']['baseline_proof'], 'criterion_sources'):
            self.assertNotIn(hidden, b)
        for f in (self.rules, self.spec, self.guide):
            self.assertNotIn(f.read_text(encoding='utf8').strip(), b)
        with self.assertRaisesRegex(ValueError, '未登记'):
            self.opening('F02', 'A', [rules, attachment])
        other = self.opening('F02', 'A', [rules])
        self.assertNotIn(self.spec.as_posix(), other)
        self.assertNotIn('共同规程全文', other)

    def test_frozen_shared_rules_can_be_selected_by_content(self):
        self.plan['instructions'] = self.rules.read_text(encoding='utf8')
        opening = self.opening('F02', 'A', ['规则=' + str(self.rules)])
        self.assertIn(self.rules.as_posix(), opening)
        self.assertNotIn('共同规程全文', opening)

    def test_target_guide_cannot_be_sent_as_shared_material(self):
        self.plan['baseline']['规则'] = 'sha256:' + self.plan['guide_sha256']
        with self.assertRaisesRegex(ValueError, '两组共同材料'):
            self.opening('F02', 'A', ['规则=' + str(self.guide)])

    def test_candidate_sees_its_own_resource_location(self):
        remote = '[规则](<https://example.invalid/frozen?rev=3>)'
        for invalid in (['其他=/mnt/doc'], ['规则='], ['规则=/docs\nextra'], ['规则=x', '规则=y']):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, '资源引用'):
                self.opening('F02', 'A', ['规则=' + str(self.rules)], invalid)
        opening = self.opening('F02', 'A', ['规则=' + str(self.rules)], ['规则=' + remote])
        self.assertIn(remote, opening)
        self.assertNotIn(str(self.rules.as_posix()), opening)

    def test_remote_worktree_uses_candidate_path_and_keeps_evaluator_binding(self):
        checkout = self.root/'mounted-checkout'
        checkout.mkdir()
        commit = 'a' * 40
        self.plan['baseline']['repo'] = commit
        git = {('--show-toplevel',): str(checkout), ('--git-dir',): '.git/worktrees/one',
               ('--git-common-dir',): '.git', ('HEAD',): commit}

        def git_output(args):
            if args[3] == 'rev-parse':
                return git[tuple(args[4:])].encode()
            return {'status': b'', 'symbolic-ref': b'one'}[args[3]]

        with patch('evidence.subprocess.check_output', side_effect=git_output):
            opening = self.opening('F02', 'A', ['规则=' + str(self.rules), 'repo=' + str(checkout)],
                                   ['repo=/workspace/checkout'])
        self.assertIn('工作树 repo：/workspace/checkout', opening)
        self.assertNotIn(checkout.as_posix(), opening)
        state = json.loads((self.root/'preflight/F02.1.A/state.json').read_bytes())
        self.assertEqual(state['resources']['repo']['path_id'], digest(str(checkout.resolve()).encode()))

    def test_explicit_unavailable_agent_rejects_even_valid_codex_handshake(self):
        for agent in ('uninstalled-test-agent', '../agents/codex'):
            with self.subTest(agent=agent):
                self.plan['agent'] = agent
                with self.assertRaisesRegex(ValueError, '(?i)agent|适配'):
                    self.opening('F02', 'A', ['规则=' + str(self.rules)])

    def test_other_agent_cli_round_trip(self):
        install = self.root / 'skill'
        package = Path(__file__).resolve().parents[1]
        shutil.copytree(package, install)
        adapter = install / 'agents' / 'fixture' / 'adapter.py'
        adapter.parent.mkdir()
        shutil.copyfile(package / 'tests/fixtures/sample_native_adapter.py', adapter)
        self.plan['agent'] = 'fixture'
        self.plan['resume'] = resume_proof(self.root, self.plan)
        write_json(self.root / 'plan.json', self.plan)
        (self.root / 'proof.txt').write_text('题面与交付一致', encoding='utf8')
        pair = dict(task='F02', repeat=1, finding='两组都交付')
        snippet = self.guide.read_text(encoding='utf8')

        def cli(script, *args, expected_returncode=0):
            proc = subprocess.run([sys.executable, '-B', str(install/'scripts'/script), str(self.root), *args],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(proc.returncode, expected_returncode, proc.stderr.decode('utf8', errors='replace'))

        for group in 'AB':
            log = self.root / (group + '.log')
            log.write_text(json.dumps(['ready', group, 'test', 'medium']) + '\n', encoding='utf8')
            guide_args = ['--guide-copy', str(self.guide)] if group == 'B' else []
            cli('evidence.py', 'F02', group, '--chat', group, '--log', str(log), '--resource',
                '规则=' + str(self.rules), *guide_args)
            opening = (self.root/f'preflight/F02.1.{group}/opening.txt').read_text(encoding='utf8')
            rows = [['model', 'test', 'medium'], ['ask', opening]]
            if group == 'B':
                rows.append(['tool', snippet])
            reply = snippet if group == 'B' else '交付'
            cost = None if group == 'B' else {'input': 12, 'uncached': 3, 'output': 1}
            rows.extend([['reply', reply], ['done', 4, cost]])
            with log.open('a', encoding='utf8') as stream:
                for row in rows:
                    stream.write(json.dumps(row) + '\n')
            task = self.plan['tasks'][1]
            cli('snapshot.py', 'F02', group, 'first', '--log', str(log), '--artifact', deliver_config(self.root, task))
            folder = f'captures/F02.1.{group}/first'
            self.assertEqual((self.root/folder/'reply.md').read_text(encoding='utf8'), reply)
            self.assertEqual((self.root/folder/'session.jsonl').read_bytes(), log.read_bytes())
            pair[group] = dict(first=dict(log=folder+'/session.jsonl', receipt=folder+'/receipt.json',
                                          delivery=folder+'/reply.md', note='通过', **check_snapshot(self.root, task, folder)),
                               reads=[dict(line=4, snippet=snippet)] if group == 'B' else [], hits=['金额相符'])
        summary = dict(conclusion='持平', scope='样例', isolation='proof.txt', cleanup='proof.txt')
        excluded = [dict(task=k, repeat=1, reason='模拟环境中止', proof=['proof.txt']) for k in ('F01','F03')]
        results = dict(pairs=[pair], excluded=excluded, stages={'3': summary})
        write_json(self.root/'results.json', results)
        cli('render_report.py')
        runs = json.loads((self.root/'metrics.json').read_text(encoding='utf8'))['runs']['F02'][0]
        self.assertTrue(runs['A']['first']['passed'])
        self.assertEqual(runs['A']['first']['usage']['uncached'], 3)
        self.assertEqual(runs['B']['reads'], [dict(line=4, snippet=snippet)])
        self.assertEqual(runs['B']['first']['seconds'], 4)
        self.assertIsNone(runs['B']['first']['usage'])
        # The same snippet also appears in B's reply. Only the tool-output line proves a read.
        pair['B']['reads'][0]['line'] = 5
        write_json(self.root/'results.json', results)
        cli('render_report.py', expected_returncode=2)
