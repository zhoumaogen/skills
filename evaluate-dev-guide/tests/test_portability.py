import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import adapter_loader
from evidence import digest, load_plan, preflight, read_json, write_json
from fixtures import sample_native_adapter as native
from fixtures.business_cases import check_snapshot, deliver_config, register_business_tasks
from formal_protocol import BASE_DIMENSIONS
from render_report import costs, render
from snapshot import capture


def lines(*events):
    return b''.join(json.dumps(event).encode() + b'\n' for event in events)


class HostEvidenceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.rules = self.root/'rules.txt'
        self.rules.write_bytes(b'common')
        self.guide = self.root/'guide.txt'
        self.guide.write_bytes(b'guide')
        task = dict(id='P01', title='T', source='request', prompt='deliver', deliverable='answer',
                    method='observe', criteria=['pass'], points=['guide'], dimensions=list(BASE_DIMENSIONS),
                    rules=[dict(id='R', section='§1', quote='guide', criterion=1)])
        self.plan = dict(phase='formal', protocol=6, tier=3, agent='alpha-cli', date='2030-01-15', module='订单',
                         model='M', effort='high', guide=self.guide.name, guide_sha256=digest(self.guide.read_bytes()),
                         baseline={'rules': 'sha256:' + digest(self.rules.read_bytes())},
                         tasks=[task, dict(task, id='P02', prompt='second'), dict(task, id='P03', prompt='third')],
                         budget={'minutes': 30, 'interventions': 3})
        register_business_tasks(self.root, self.plan['tasks'])
        write_json(self.root/'plan.json', self.plan)
        loader = patch.object(adapter_loader, '_load', return_value=native)
        loader.start()
        self.addCleanup(loader.stop)

        def ready(raw, plan, chat):
            handshake, = native.events(raw)
            if handshake[:4] != ['ready', chat, plan['model'], plan['effort']]:
                raise ValueError('wrong session')
            return {'mode': handshake[4]}

        def check_context(records, plan):
            expected = ['model', plan['model'], plan['effort'], plan['chat'], plan['settings']['mode']]
            if any(row != expected for row in records if row[0] == 'model'):
                raise ValueError('wrong runtime context')

        for method, impl in [('check_ready', ready), ('check_model', check_context)]:
            mock = patch.object(native, method, impl)
            mock.start()
            self.addCleanup(mock.stop)
        quiet = redirect_stdout(StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def prepare(self, group, mode='read'):
        log = self.root/(group + '.log')
        log.write_bytes(lines(['ready', group, 'M', 'high', mode]).rstrip(b'\n'))
        args = SimpleNamespace(round_dir=self.root, task='P01', repeat=1, group=group, chat=group, log=log,
                               resource=['rules=' + str(self.rules)], reference=None,
                               guide_copy=self.guide if group == 'B' else None)
        preflight(args)
        opening = self.root/f'preflight/P01.1.{group}/opening.txt'
        log.write_bytes(log.read_bytes() + b'\r\n' + lines(['model', 'M', 'high', group, mode],
                        ['ask', opening.read_text(encoding='utf8')], ['reply', 'complete'],
                        ['done', 1, {'input': 12, 'output': 0}]))
        return log

    def freeze(self, group, phase, with_artifact=True):
        task = self.plan['tasks'][0]
        args = SimpleNamespace(round_dir=self.root, task='P01', repeat=1, group=group, log=self.root/(group+'.log'),
                               stage=phase, repo=[], artifact=[deliver_config(self.root, task)] if with_artifact else [])
        capture(args)
        folder = f'captures/P01.1.{group}/{phase}'
        if with_artifact:
            verdict = check_snapshot(self.root, task, folder)
        else:
            record = self.root/'claimed-check.txt'
            record.write_text('passed', encoding='utf8')
            verdict = dict(proof=[record.name], checks=[True], criterion_proof=[dict(file=record.name, locator='passed')])
        return dict(log=folder+'/session.jsonl', receipt=folder+'/receipt.json', delivery=folder+'/reply.md',
                    note='checked', **verdict)

    def test_explicit_host_and_symmetric_settings_check(self):
        del self.plan['agent']
        write_json(self.root/'plan.json', self.plan)
        with self.assertRaisesRegex(ValueError, 'agent'):
            load_plan(self.root, archived=True)
        with self.assertRaisesRegex(ValueError, 'agent'):
            self.prepare('A')
        self.plan['agent'] = 'alpha-cli'
        write_json(self.root/'plan.json', self.plan)
        self.prepare('B')
        with self.assertRaisesRegex(ValueError, '运行设置'):
            self.prepare('A', 'write')
        self.prepare('A')
        state = read_json(self.root/'preflight/P01.1.A/state.json')
        self.assertEqual((state['agent'], state['chat'], state['settings']), ('alpha-cli', 'A', {'mode': 'read'}))

    def test_capture_rejects_mixed_context_and_replaced_first(self):
        log = self.prepare('A')
        first = log.read_bytes()
        for chat, mode in [('B', 'read'), ('A', 'write')]:
            with self.subTest(chat=chat, mode=mode):
                log.write_bytes(first + lines(['model', 'M', 'high', chat, mode]))
                with self.assertRaisesRegex(ValueError, 'runtime context'):
                    self.freeze('A', 'first')
        log.write_bytes(first)
        self.freeze('A', 'first')
        log.write_bytes(first.replace(b'complete', b'replaced'))
        with self.assertRaisesRegex(ValueError, '前一次交付'):
            self.freeze('A', 'final')

    def test_final_capture_must_extend_the_sealed_second_attempt(self):
        log = self.prepare('A')
        self.freeze('A', 'first')
        first = log.read_bytes()
        second = first + lines(['ask', 'correct output'], ['reply', 'revised'], ['done', 1, None])
        log.write_bytes(second)
        self.freeze('A', 'attempt2')
        third = lines(['ask', 'verify output'], ['reply', 'verified'], ['done', 1, None])
        log.write_bytes(first + third)
        with self.assertRaisesRegex(ValueError, '前一次交付'):
            self.freeze('A', 'final')
        log.write_bytes(second + third)
        self.freeze('A', 'final')

    def progressive_results(self, artifact_for_b=True):
        pair = dict(task='P01', repeat=1, finding='equal')
        for group in 'AB':
            self.prepare(group)
            pair[group] = dict(first=self.freeze(group, 'first', group == 'A' or artifact_for_b), reads=[], hits=[None])
        summary = dict(conclusion='equal', scope='fixture', isolation='rules.txt', cleanup='rules.txt')
        excluded = [dict(task=k, repeat=1, reason='fixture unavailable', proof=['rules.txt']) for k in ('P02','P03')]
        result = dict(pairs=[pair], stages={'3': summary}, excluded=excluded)
        write_json(self.root/'results.json', result)
        return pair

    def test_text_reply_alone_cannot_pass_business_development(self):
        self.progressive_results(artifact_for_b=False)
        with self.assertRaisesRegex(ValueError, '交付|产物|改动'):
            render(self.root)

    def test_rebuild_checks_receipts_and_preserves_partial_usage(self):
        pair = self.progressive_results()
        render(self.root)
        metrics = read_json(self.root/'metrics.json')
        self.assertEqual(metrics['agent'], 'alpha-cli')
        runs = metrics['runs']
        self.assertEqual(runs['P01'][0]['A']['first']['usage'], {'input': 12, 'uncached': None, 'output': 0})
        self.assertEqual(costs(runs).count('未测得'), 4)
        receipt_path = self.root/pair['B']['first']['receipt']
        original = read_json(receipt_path)
        for change in [dict(chat='A'), dict(phase='final'), dict(agent='codex')]:
            with self.subTest(change=change):
                write_json(receipt_path, dict(original, **change))
                with self.assertRaisesRegex(ValueError, '收据|宿主'):
                    render(self.root)


    def test_simulated_new_host_cli_feedback_and_archive_replay(self):
        package = Path(__file__).resolve().parents[1]
        install = self.root/'skill'
        shutil.copytree(package, install, ignore=shutil.ignore_patterns('__pycache__'))
        self.plan['agent'] = 'fresh-fixture-peer'
        write_json(self.root/'plan.json', self.plan)
        adapter = install/'agents'/self.plan['agent']/'adapter.py'
        adapter.parent.mkdir()
        shutil.copyfile(native.__file__, adapter)
        task = self.plan['tasks'][0]
        pair = dict(task=task['id'], repeat=1, finding='离线模拟首次交付和反馈')
        report = '正式轮对比报告.html'

        def cli(script, root, *args, error=None):
            cmd = [sys.executable, '-B', '-X', 'utf8', str(install/'scripts'/script), str(root), *args]
            proc = subprocess.run(cmd, capture_output=True, encoding='utf8')
            self.assertEqual(proc.returncode, 0 if error is None else 2, proc.stderr)
            if error is not None:
                self.assertIn(error, proc.stderr)

        for group in 'AB':
            log = self.root/(group + '-native.jsonl')
            log.write_bytes(lines(['ready', group, 'M', 'high']))
            guide_args = ['--guide-copy', str(self.guide)] if group == 'B' else []
            cli('evidence.py', self.root, task['id'], group, '--chat', group, '--log', str(log),
                '--resource', 'rules=' + str(self.rules), *guide_args)
            opening = (self.root/f"preflight/{task['id']}.1.{group}/opening.txt").read_text(encoding='utf8')
            self.assertEqual('开发指南引用：' in opening, group == 'B')
            rows = [['model', 'M', 'high'], ['ask', opening]]
            if group == 'B':
                rows.append(['tool', 'guide'])
            rows.extend([['reply', '首次交付'], ['done', 1, {'input': 12, 'output': 0}]])
            log.write_bytes(log.read_bytes() + lines(*rows))
            stages = ('first', 'final') if group == 'A' else ('first',)
            pair[group] = dict(reads=[dict(line=4, snippet='guide')] if group == 'B' else [], hits=[None])
            for stage in stages:
                artifact = deliver_config(self.root, task, correct=group == 'B' or stage == 'final')
                capture_args = (task['id'], group, stage, '--log', str(log), '--artifact', artifact)
                if stage == 'final':
                    original = log.read_bytes()
                    feedback = ['ask', '请修正订单备注保存行为。']
                    log.write_bytes(original + lines(['model', 'other', 'high'], feedback))
                    cli('snapshot.py', self.root, *capture_args, error='unexpected model')
                    log.write_bytes(original + lines(['model', 'M', 'high'], feedback, ['reply', '修正交付'],
                                                     ['done', 2, {'input': 18, 'output': 1}]))
                cli('snapshot.py', self.root, *capture_args)
                folder = f"captures/{task['id']}.1.{group}/{stage}"
                pair[group][stage] = dict(log=folder+'/session.jsonl', receipt=folder+'/receipt.json',
                                          delivery=folder+'/reply.md', note='按订单用例离线验收',
                                          **check_snapshot(self.root, task, folder))

        summary = dict(conclusion='模拟 A/B 验收完成', scope='非真实宿主', isolation='rules.txt', cleanup='rules.txt')
        excluded = [dict(task=k, repeat=1, reason='离线夹具只执行一对', proof=['rules.txt']) for k in ('P02', 'P03')]
        write_json(self.root/'results.json', dict(pairs=[pair], stages={'3': summary}, excluded=excluded))
        cli('render_report.py', self.root, '--through', '3')
        metrics = read_json(self.root/'metrics.json')
        self.assertEqual(metrics['agent'], self.plan['agent'])
        run = metrics['runs'][task['id']][0]
        self.assertFalse(run['A']['first']['passed'])
        self.assertTrue(run['A']['final']['passed'])
        self.assertTrue(run['B']['first']['passed'])
        self.assertEqual(run['A']['final']['intervention_lines'], [7])
        self.assertEqual(run['A']['final']['seconds'], 2)
        self.assertEqual(run['A']['final']['usage']['input'], 18)
        self.assertEqual(run['B']['reads'], [dict(line=4, snippet='guide')])
        replay = self.root/'replay'
        with zipfile.ZipFile(self.root/'stages/3/evidence.zip') as archive:
            archive.extractall(replay)
        cli('render_report.py', replay, '--through', '3')
        self.assertEqual(read_json(replay/'metrics.json'), metrics)
        self.assertEqual((replay/report).read_bytes(), (self.root/report).read_bytes())
