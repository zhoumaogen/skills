import json
import re
import shutil
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import adapter_loader
from dimension_results import DIMENSIONS
from evidence import digest, preflight, read_json, write_json
from fixtures import sample_native_adapter
from fixtures.resume import resume_proof
from fixtures.business_cases import check_snapshot, deliver_config, register_business_tasks
from formal_protocol import ACTIVE_BASE_DIMENSIONS, BASE_DIMENSIONS, scheduled_pairs
from render_report import ROUND_DIMENSIONS, EvidenceFiles, read_run, render, round_pair_panel, round_rating_panel
from snapshot import capture


class DimensionReportTest(unittest.TestCase):
    def test_report_explains_final_grade_cap_inside_collapsible_score_breakdown(self):
        rating = dict(rounds=[], grade='A', score=94.99, raw_score=98.26,
                      business={'points': 90}, bonus={'points': 8.26})
        header = round_rating_panel(rating, [], format_version=5)
        self.assertIn('<strong>94.99</strong>', header)
        self.assertIn('<td>98.26</td>', header)
        self.assertIn('S 级评级条件未全部满足', header)
        self.assertNotIn('S 级单轮条件', header)

    def test_report_shows_cost_deduction_and_single_earned_total(self):
        item = dict(task='F06', repeat=1, business_points=9.10, passed_checks=3, total_checks=3,
                    cost_deduction=.40, bonus_parts=dict(feedback=0, input=0, time=0), bonus_points=0, points=9.10)
        rating = dict(rounds=[item], grade='A', score=86.63, raw_score=86.63,
                      business={'points': 85.10}, bonus={'points': 1.53})
        header = round_rating_panel(rating, [('F06', 1)], format_version=7)
        self.assertIn('<strong>86.63</strong>', header)
        self.assertIn('9.10（3/3）', header)
        self.assertIn('成本超出扣 0.40 分', header)
        self.assertNotIn('S 级评级条件未全部满足', header)

        item.update(business_points=8.60, cost_deduction=.90, intervention_deduction=.50)
        header = round_rating_panel(rating, [('F06', 1)], format_version=8)
        self.assertIn('人工介入扣 0.50 分', header)
        self.assertIn('成本超出扣 0.40 分', header)

        rating.update(item_score=79.53, overall_bonus=dict(
            points=3.34, max_points=10, components=dict(completion=1, feedback=1, input=.72, time=.62, benchmark=0)))
        header = round_rating_panel(rating, [('F06', 1)], format_version=9)
        self.assertIn('79.53 / 90', header)
        self.assertIn('B 组整体附加分', header)
        self.assertIn('3.34 / 10', header)
        self.assertIn('整体输入节省 0.72', header)

    def test_round_shows_up_to_three_recorded_deliveries_and_stops_after_pass(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for index, phase in enumerate(('first', 'attempt2', 'final'), 1):
                (root/f'{phase}.jsonl').write_bytes(b'{}\n' * index)
            snapshots = [
                dict(log=f'{phase}.jsonl', facts=dict(passed=outcome, checks=[check, True], input_lines=list(range(attempt))))
                for phase, attempt, outcome, check in (('first', 1, False, None), ('attempt2', 2, False, False),
                                                       ('final', 3, True, True))
            ]
            run = dict(first=snapshots[0], attempts=snapshots[1:2], final=snapshots[2],
                       hits=[False], reads=[], final_hits=['已验收的知识点'])
            task = dict(criteria=['业务结果符合约定', '既有规则仍成立'], points=['指南条款'])
            start = ('preflight/', dict(chat='test', resources={}), dict(settings={}), b'', '要求')
            with patch('render_report.start_record', return_value=start), patch(
                    'render_report.stage_record', side_effect=lambda book, plan, task, stage, *args: (stage['facts'], [])):
                facts = read_run(EvidenceFiles(root), {}, task, 1, 'A', run, set(), version=4)
                self.assertEqual([stage['passed'] for stage in facts['attempts']], [False, False, True])
                self.assertEqual(facts['hits'], ['已验收的知识点'])
                html = round_pair_panel(task, dict(finding='复验通过'),
                                        dict(A=facts, B=dict(attempts=[facts['final']])))
                self.assertIn('第 3 次', html)
                self.assertNotIn('第 4 次', html)
                self.assertIn('attempt-status unknown', html)
                self.assertIn('attempt-status fail', html)
                self.assertIn('attempt-status pass', html)
                strips = round_pair_panel(task, dict(finding='复验通过'),
                                          dict(A=facts, B=dict(attempts=[facts['final']])),
                                          strips=True, first_pass_only=True)
                final_row = strips.split('既有规则仍成立</th>', 1)[1].split('</tr>', 1)[0]
                self.assertEqual(re.findall(r'class="attempt-mark (\w+)"', final_row),
                                 ['pass', 'empty', 'empty', 'pass', 'empty', 'empty'])
                self.assertIn('第 2 次：此前已通过', final_row)
                with self.assertRaisesRegex(ValueError, '最多三次'):
                    read_run(EvidenceFiles(root), {}, task, 1, 'A', dict(run, attempts=snapshots[:2]), set(), version=4)
                run['first']['facts']['passed'] = True
                with self.assertRaisesRegex(ValueError, '验收通过后'):
                    read_run(EvidenceFiles(root), {}, task, 1, 'A', run, set(), version=4)

    def test_protocol_four_archive_keeps_its_published_dimension_contract(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root/'guide.md').write_bytes(b'keep record')
        (root/'evidence.txt').write_bytes(b'archived exclusion')
        rule = dict(id='record', section='history', quote='keep record', criterion=1)
        tasks = [dict(id=f'F{i}', title=f'case {i}', source='request', prompt=f'check case {i}',
                      deliverable='record', method='check result', criteria=['record exists'], points=['record'],
                      dimensions=['find','apply'], rules=[rule]) for i in range(3)]
        write_json(root/'plan.json', dict(phase='formal', protocol=4, tier=3, agent='codex', module='模拟历史订单模块',
                   model='test', effort='medium', date='2030-01-15', guide='guide.md',
                   guide_sha256=digest((root/'guide.md').read_bytes()), tasks=tasks,
                   baseline={'doc':'sha256:'+digest((root/'evidence.txt').read_bytes())},
                   budget=dict(minutes=5, interventions=1)))
        stage = dict(conclusion='无有效样本', scope='旧协议', isolation='evidence.txt', cleanup='evidence.txt')
        write_json(root/'results.json', dict(through=3, stages={'3':stage}, pairs=[], continue_after={},
                   excluded=[dict(task=t['id'], repeat=1, reason='记录缺失', proof=['evidence.txt']) for t in tasks]))
        with redirect_stdout(StringIO()):
            render(root)
        metrics = read_json(root/'metrics.json')
        self.assertNotIn('guide_rating', metrics)
        self.assertEqual(set(metrics['dimensions']), {'find', 'apply', 'gap', 'boundary', 'stability'})
        self.assertEqual(metrics['schedule'][0]['dimensions'], ['find','apply'])
        self.assertIn('五维诊断与指南修订建议', (root/'正式轮对比报告.html').read_text(encoding='utf8'))

    def test_progressive_archives_keep_fixed_sections_and_replay_independently(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)/'round'
        root.mkdir()
        self.enter_patch = patch.object(adapter_loader, '_load', return_value=sample_native_adapter)
        self.enter_patch.start()
        self.addCleanup(self.enter_patch.stop)
        quiet = redirect_stdout(StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)
        guide = root/'guide.md'
        guide.write_text('开放订单可以编辑。', encoding='utf8')
        proof = root/'proof.txt'
        proof.write_text('审计导出接口契约：下游读取字段 orderStatus。', encoding='utf8')
        rule = dict(id='edit', section='可编辑性', quote='开放订单可以编辑。', criterion=1)
        tasks = [dict(id=f'T{i}', title=f'业务场景 {i}', source='业务条件', prompt=f'处理第{i}种订单状态。',
                      deliverable='判定', method='核对真实返回', criteria=['状态正确'], points=['可编辑性'],
                      dimensions=list(BASE_DIMENSIONS), rules=[rule]) for i in range(1,8)]
        tasks[3]['dimensions'].append('find')
        tasks[4]['dimensions'].append('apply')
        tasks[5].update(dimensions=[*BASE_DIMENSIONS, 'gap'], gap=dict(criterion=1, basis='订单模型业务约束'))
        tasks[6]['dimensions'].append('boundary')
        for task, case, condition in [(tasks[4], 'applies', '开放'), (tasks[6], 'exempt', '已关闭')]:
            task['boundary'] = dict(rule='edit', criterion=1, case=case, condition=condition)
        for index in (0, 4):
            tasks[index]['repeats'] = 2
        register_business_tasks(root, tasks)
        for index in (1, 5):
            tasks[index].update(points=[], rules=[])
        by_id = {t['id']: t for t in tasks}
        plan = dict(phase='formal', protocol=7, tier=9, agent='fixture', module='订单', model='test', effort='medium',
                    date='2030-01-15', guide=guide.name, guide_sha256=digest(guide.read_bytes()),
                    baseline={'rules':'sha256:'+digest(proof.read_bytes())}, tasks=tasks,
                    budget=dict(minutes=30, interventions=3))
        plan['resume'] = resume_proof(root, plan)
        write_json(root/'plan.json', plan)
        stopped = root/'stopped.txt'
        stopped.write_text('评估会话第 2 条记录。用户说：样例题验收至此。', encoding='utf8')
        schedule = scheduled_pairs(plan)
        summaries = {str(n):dict(conclusion=f'累计{n}轮结论', scope=f'截至{n}轮', isolation=proof.name,
                                 cleanup=proof.name) for n in (3, 6, 9)}
        pairs, decisions = [], {}
        for end in (3, 6, 9):
            for tid, rep in schedule[end-3:end]:
                pair = dict(task=tid, repeat=rep, finding='检查首份答复')
                for group in 'AB':
                    key = f'{tid}.{rep}.{group}'
                    log = root/'raw.log'
                    log.write_bytes((json.dumps(['ready',key,'test','medium'])+'\n').encode())
                    args = SimpleNamespace(round_dir=root, task=tid, repeat=rep, group=group, chat=key, log=log,
                                           resource=['rules='+str(proof)], reference=None,
                                           guide_copy=guide if group=='B' else None)
                    preflight(args)
                    opening = (root/'preflight'/key/'opening.txt').read_text(encoding='utf8')
                    self.assertIn(by_id[tid]['prompt'], opening)
                    for private in (by_id[tid]['scenario']['baseline_proof'], '验收底稿', 'criterion_sources'):
                        self.assertNotIn(private, opening)
                    rows = [['model','test','medium'], ['ask',opening]]
                    reads = []
                    if group == 'B' and by_id[tid]['points']:
                        rows.append(['tool', rule['quote']])
                        reads.append(dict(line=4, snippet=rule['quote']))
                    tokens = dict(input=10, uncached=2, output=0) if group == 'A' else dict(input=12, uncached=3, output=1)
                    if group == 'B' and tid == 'T3':
                        tokens['uncached'] = None
                    rows.extend([['reply','交付'], ['done',6 if group == 'A' else 4, tokens]])
                    with log.open('ab') as stream:
                        for row in rows:
                            stream.write((json.dumps(row)+'\n').encode())
                    artifact = deliver_config(root, by_id[tid], correct=group == 'B' or tid not in ('T1', 'T2'))
                    capture(SimpleNamespace(round_dir=root, task=tid, repeat=rep, group=group,
                                            log=log, stage='first', repo=[], artifact=[artifact]))
                    folder = f'captures/{key}/first'
                    verdict = check_snapshot(root, by_id[tid], folder)
                    pair[group] = dict(first=dict(log=folder+'/session.jsonl', receipt=folder+'/receipt.json',
                                                  delivery=folder+'/reply.md', note='已验收', **verdict),
                                       reads=reads, hits=['业务结果' if verdict['checks'][0] else False for _ in by_id[tid]['points']])
                    if tid == 'T1':
                        pair[group]['stop'] = dict(kind='user_stop', reason='用户要求结束本题',
                                                   proof=dict(file=stopped.name, locator='评估会话第 2 条记录'))
                    if tid == 'T2' and group == 'A':
                        with log.open('ab') as stream:
                            for event in [['ask', '再次归档生成了第二个归档号，请修复。'], ['reply', '已修复并交付配置。']]:
                                stream.write((json.dumps(event)+'\n').encode())
                        capture(SimpleNamespace(round_dir=root, task=tid, repeat=rep, group=group, log=log,
                                                stage='final', repo=[], artifact=[deliver_config(root, by_id[tid])]))
                        final_folder = f'captures/{key}/final'
                        pair[group]['final'] = dict(log=final_folder+'/session.jsonl', receipt=final_folder+'/receipt.json',
                                                    delivery=final_folder+'/reply.md', note='已复核再次归档',
                                                    **check_snapshot(root, by_id[tid], final_folder))
                if tid in ('T4','T5'):
                    pair['diagnosis'] = dict(rules={'edit':dict(search_lines=[])})
                if tid == 'T6':
                    pair['diagnosis'] = {}
                    pair['diagnosis']['gap'] = dict(status='missing', section='审计导出', detail='补充审计字段兼容约定',
                                                   quotes=[], proof=dict(file=proof.name,locator='orderStatus'))
                pairs.append(pair)
            future = [dict(task='T5',repeat=2,reason='后段临时记录',proof=['future-only'])] if end<9 else []
            results = dict(stages=summaries, pairs=pairs, excluded=future, continue_after=decisions)
            write_json(root/'results.json', results)
            if end == 3:
                overlap = dict(task='T1', repeat=1, reason='重复登记', proof=[proof.name])
                write_json(root/'results.json', dict(results, excluded=[*future, overlap]))
                with self.assertRaisesRegex(ValueError, '配对与排除记录重复'):
                    render(root,through=3)
                write_json(root/'results.json', results)
            if end == 6:
                pairs[0]['B']['first']['checks'][0] = False
                write_json(root/'results.json', results)
                with self.assertRaisesRegex(ValueError,'配对评分'):
                    render(root,through=6)
                pairs[0]['B']['first']['checks'][0] = True
                summaries['3']['conclusion'] = '改写了已交付的解释'
                write_json(root/'results.json', results)
                with self.assertRaisesRegex(ValueError,'结论或范围'):
                    render(root,through=6)
                summaries['3']['conclusion'] = '累计3轮结论'
                write_json(root/'results.json', results)
                before = proof.read_bytes()
                proof.write_bytes(before + b'x')
                with self.assertRaisesRegex(ValueError,'复用证据内容'):
                    render(root,through=6)
                proof.write_bytes(before)
                self.assertFalse((root/'stages'/'6').exists())
            if end == 9:
                original = decisions['3']['reply']
                decisions['3']['reply'] = '改写先前的继续回复'
                write_json(root/'results.json', results)
                with self.assertRaisesRegex(ValueError, '继续决定发生变化'):
                    render(root,through=9)
                decisions['3']['reply'] = original
                write_json(root/'results.json', results)
            if end == 9:
                fresh = Path(temp.name)/'fresh-final'
                shutil.copytree(root, fresh)
            render(root, through=end if end>3 else None)
            checkpoint = root/'stages'/str(end)
            name = '正式轮对比报告.html'
            html = (checkpoint/name).read_text(encoding='utf8')
            self.assertEqual(re.findall(r'<h2>(.*?)</h2>', html), ['评估结论', '综合结果', '分项评估', '资源消耗', '适用范围'])
            self.assertNotIn('href=', html)
            self.assertIn('A 组提前结案　用户要求结束本题', html)
            for process_text in ('本阶段最高', '开场前状态', '原始提示词', '阶段继续决定', '评估者验收记录'):
                self.assertNotIn(process_text, html)
            articles = re.findall(r'<article class="evaluation-round">.*?</article>', html, re.S)
            self.assertEqual(len(articles), end)
            self.assertEqual(re.findall(r'class="evaluation-batch"><h3>第 (\d+) 轮</h3>', html),
                             [str(i) for i in range(1, end // 3 + 1)])
            for slot, block in enumerate(articles, 1):
                self.assertIn(f'第 {slot} 项 · ', block)
                self.assertIn('class="dimension-tag">业务验收', block)
                self.assertIn('class="grid round-resources"', block)
                self.assertIn('完整输入 token', block)
                self.assertIn('人工介入', block)
                self.assertIn('有效耗时', block)
                self.assertIn('class="attempt-mark pass"', block)
            self.assertNotIn('首次交付', html)
            self.assertRegex(articles[1], r'(?s)attempt-mark fail[^<]*</span><span class="attempt-mark pass"')
            self.assertIn('aria-label="第 2 次：未进行"', articles[0])
            self.assertNotIn('>第 2 次<', html)
            for heading in ROUND_DIMENSIONS.values():
                self.assertIn(heading,html)
            self.assertNotIn('S 级单轮条件', html)
            self.assertIn('<th scope="colgroup" colspan="4">单项附加分</th>', html)
            self.assertIn('附加分小计', html)
            self.assertEqual((root/name).read_text(encoding='utf8'), html)
            self.assertNotIn('逐轮人工介入与资源消耗', html)
            for base in (checkpoint, root):
                for link in re.findall(r'href="([^"]+)"',(base/name).read_text(encoding='utf8')):
                    self.assertTrue((base/unquote(link)).is_file(),link)
                for line in (base/'SHA256.txt').read_text(encoding='utf8').splitlines():
                    hash_, filename = line.split('  ',1)
                    self.assertEqual(hash_,digest((base/filename).read_bytes()))
            metrics = read_json(checkpoint/'metrics.json')
            rating = metrics['guide_rating']
            self.assertEqual(rating['valid_pairs'], end)
            self.assertEqual(rating['version'], 7)
            self.assertEqual(rating['dimensions'], {})
            self.assertEqual(len(rating['rounds']), end)
            for record in rating['rounds']:
                self.assertEqual(record['A']['input'], 10)
                self.assertEqual(record['B']['input'], 12)
                self.assertFalse(record['s_eligible'])
            header = html.partition('</header>')[0].partition('<header>')[2]
            self.assertLess(header.index('</h1>'), header.index('class="guide-rating"'))
            self.assertIn('<details><summary>评分明细</summary>', header)
            self.assertIn('B 组（有指南）评分与评级', header)
            self.assertIn('<th scope="col" rowspan="2">业务表现</th>', header)
            for factor in ('人工介入', '输入 token', '耗时'):
                self.assertIn(f'<th scope="col">{factor}</th>', header)
            self.assertNotIn('有效 A/B 配对', header)
            self.assertNotIn(f'累计{end}轮结论', header)
            self.assertIn(f'累计{end}轮结论', html)
            self.assertIn(f'data-grade="{rating["grade"]}"', header)
            self.assertIn(f'<strong>{rating["score"]:.2f}</strong><span> / 100 分</span>', header)
            for tid in {tid for tid, _ in schedule[:end]}:
                task_metrics = metrics['business_tasks'][tid]
                for field in ('scenario', 'criteria', 'criterion_sources'):
                    self.assertEqual(task_metrics[field], by_id[tid][field])
                self.assertIn(by_id[tid]['scenario']['entry'], html)
                for record in metrics['runs'][tid]:
                    for group in 'AB':
                        self.assertEqual(len(record[group]['final']['criterion_proof']), len(by_id[tid]['criteria']))
            self.assertEqual([ (s['task'], s['repeat']) for s in metrics['schedule']], schedule[:end])
            expected_focus = [['first_delivery'], ['independence'], ['knowledge','transfer'],
                              ['find'], ['apply'], ['gap'], ['boundary'], ['stability'], ['stability']]
            self.assertEqual([item['focus'] for item in metrics['schedule']], expected_focus[:end])
            self.assertEqual(metrics['summary']['groups']['A']['pairs'],end)
            dims = metrics['dimensions']
            self.assertEqual(len(dims), 9)
            covered = set(ACTIVE_BASE_DIMENSIONS)
            if end >= 6:
                covered.update(('find','apply','gap'))
            if end == 9:
                covered.update(('boundary','stability'))
            self.assertEqual({k for k,v in dims.items() if v['status'] == '已核查'}, covered)
            self.assertEqual(dims['stability']['status'], '尚未运行' if end<9 else '已核查')
            misses = sum(tid == 'T1' for tid, _ in schedule[:end])
            total_checks = sum(len(by_id[tid]['criteria']) for tid, _ in schedule[:end])
            self.assertEqual(dims['first_delivery']['groups']['A']['passed_checks'], total_checks - misses)
            self.assertEqual(dims['first_delivery']['groups']['B']['total_checks'], total_checks)
            t2 = metrics['runs']['T2'][0]['A']
            self.assertFalse(t2['first']['passed'])
            self.assertTrue(t2['final']['passed'])
            self.assertNotEqual(t2['first']['criterion_proof'], t2['final']['criterion_proof'])
            self.assertEqual(dims['independence']['groups']['A']['zero_count'], end - misses - 1)
            self.assertEqual(sum(record['A']['interventions'] for record in rating['rounds']), 1)
            self.assertEqual(sum(record['B']['interventions'] for record in rating['rounds']), 0)
            self.assertEqual(dims['knowledge']['groups']['A']['confirmed'],
                             sum(bool(by_id[tid]['points']) and tid != 'T1' for tid in {t for t, _ in schedule[:end]}))
            for item in metrics['schedule']:
                self.assertTrue({'first_delivery', 'independence'} <= set(item['dimensions']))
                self.assertEqual('knowledge' in item['dimensions'], bool(by_id[item['task']]['points']))
                self.assertEqual('transfer' in item['dimensions'], item['task'] == 'T3')
                self.assertFalse({'feedback', 'resources'}.intersection(item['dimensions']))
                self.assertTrue(set(item['dimensions']) <= dims.keys())
            if end == 9:
                self.assertEqual(len(dims['stability']['rows']), 2)
            replay = Path(temp.name)/str(end)
            with zipfile.ZipFile(checkpoint/'evidence.zip') as archive:
                self.assertNotIn('future-only', archive.namelist())
                for t in tasks:
                    self.assertEqual(digest(archive.read(t['scenario']['baseline_proof'])), t['scenario']['baseline_sha256'])
                for tid, rep in schedule[end:]:
                    self.assertFalse(any(n.startswith(f'captures/{tid}.{rep}.') for n in archive.namelist()))
                archive.extractall(replay)
            snapshot = read_json(replay/'results.json')
            self.assertEqual(list(snapshot['stages']),[str(end)])
            self.assertEqual(snapshot['continue_after'], decisions)
            self.assertEqual(metrics['continue_after'], decisions)
            for d in decisions.values():
                self.assertNotIn(d['reply'], html)
                self.assertNotIn(d['source'], html)
            self.assertEqual(len(snapshot['pairs']),end)
            render(replay,through=end)
            self.assertEqual((replay/name).read_bytes(),(checkpoint/name).read_bytes())
            self.assertEqual(read_json(replay/'metrics.json'), metrics)
            snapshot['guide_rating_version'] = 1
            snapshot['report_format_version'] = 1
            write_json(replay/'results.json', snapshot)
            render(replay,through=end)
            legacy = read_json(replay/'metrics.json')
            self.assertEqual((legacy['guide_rating']['score'], legacy['guide_rating']['grade']),
                             {3: (45, 'B'), 6: (60, 'B'), 9: (75, 'A')}[end])
            self.assertEqual(legacy['runs'], metrics['runs'])
            self.assertEqual(len(legacy['dimensions']), 10)
            self.assertNotIn('S 级单轮条件', (replay/name).read_text(encoding='utf8'))
            if end == 3:
                self.assertEqual(snapshot.pop('report_format_version'), 1)
                self.assertEqual(snapshot.pop('guide_rating_version'), 1)
                write_json(replay/'results.json', snapshot)
                render(replay)
                self.assertNotIn('guide_rating', read_json(replay/'metrics.json'))
                self.assertNotIn('class="guide-rating"', (replay/name).read_text(encoding='utf8'))
            if end < 9:
                decisions[str(end)] = dict(decision='continue', reply=f'同意继续到第{end+3}轮',
                                           source=f'测试评估会话，第{end}轮报告后的回复')
                write_json(root/'results.json', results)
        recommendation = dict(text='在批量变更示例中增加 <空差量> 的返回值和写入预期。',
                              proof=dict(file=proof.name, locator='orderStatus'))
        checkpoint = root/'stages'/'9'
        archived = {name_: (checkpoint/name_).read_bytes()
                    for name_ in (name, 'results.json', 'metrics.json', 'SHA256.txt', 'evidence.zip')}
        summaries['9']['recommendations'] = [recommendation] * 6
        write_json(root/'results.json', results)
        with self.assertRaisesRegex(ValueError, '最多五项'):
            render(root, through=9)
        summaries['9']['recommendations'] = [recommendation]
        write_json(root/'results.json', results)
        write_json(fresh/'results.json', results)
        for base in (root, fresh):
            render(base, through=9)
            render(base, through=9)
            html = (base/name).read_text(encoding='utf8')
            self.assertEqual(re.findall(r'<h2>(.*?)</h2>', html)[-1], '指南优化建议')
            self.assertEqual(html.count('增加 &lt;空差量&gt; 的返回值和写入预期。'), 1)
            self.assertNotIn('可选加测', html)
            manifest = (base/'SHA256.txt').read_text(encoding='utf8')
            self.assertIn(f"{digest((base/name).read_bytes())}  {name}", manifest)
        for name_, original in archived.items():
            self.assertEqual((checkpoint/name_).read_bytes(), original)
        with zipfile.ZipFile(fresh/'stages'/'9'/'evidence.zip') as archive:
            self.assertEqual(json.loads(archive.read('results.json'))['stages']['9']['recommendations'],
                             [recommendation])
            self.assertIn('指南优化建议', archive.read(name).decode('utf8'))
            archive.extractall(Path(temp.name)/'recommendation-replay')
        replay = Path(temp.name)/'recommendation-replay'
        render(replay, through=9)
        self.assertEqual((fresh/name).read_bytes(), (replay/name).read_bytes())
        current=(root/name).read_bytes()
        render(root,through=3)
        self.assertEqual((root/name).read_bytes(),current)
        summaries['3']['conclusion']='阶段3变动'
        write_json(root/'results.json',dict(stages=summaries,pairs=pairs))
        with self.assertRaisesRegex(ValueError,'已封存'):
            render(root,through=3)
