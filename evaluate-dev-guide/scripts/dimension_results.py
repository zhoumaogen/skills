"""从核验过的交付、原生阅读记录及独立核查计算指南诊断。"""
from adapter_loader import adapter_for, require
from formal_protocol import extension_indices

DIMENSIONS = {
    'find': '关键规则能否找到', 'apply': '读到规则后能否正确应用', 'gap': '指南缺失、错误或过期',
    'boundary': '规则适用边界', 'stability': '效果能否重复',
}
GAPS = {'missing': '缺失', 'incorrect': '错误', 'outdated': '过期', 'conflict': '前后冲突',
        'covered': '已覆盖', 'unknown': '未能判定'}
CHECK = {True: '通过', False: '失败', None: '未验证'}


def transfer_dimension(plan, runs, version=2):
    stage = 'final' if version >= 4 else 'first'
    label = '最终' if version >= 4 else '首次'
    rows = []
    for task in plan['tasks']:
        for i in extension_indices(task):
            for pair in runs.get(task['id'], []):
                checks = {group: pair[group][stage]['checks'][i] for group in 'AB'}
                rows.append(dict(task_id=task['id'], repeat=pair['repeat'], criterion=i + 1,
                                 observation=task['criteria'][i], **checks))
    groups = {g: dict(passed=sum(row[g] is True for row in rows), total=len(rows),
                      unknown=sum(row[g] is None for row in rows)) for g in 'AB'}
    if not rows:
        return dict(status='无有效样本', summary='本阶段无可验收的规则迁移项。', groups=groups, rows=rows)
    summary = '，'.join(f"{g} 组{label}通过 {data['passed']}/{data['total']} 项"
                        + (f"（{data['unknown']} 项未验证）" if data['unknown'] else '') for g, data in groups.items())
    return dict(status='已核查', summary=summary + '。', groups=groups, rows=rows)


def reference(book, data):
    require(isinstance(data, dict) and isinstance(data.get('locator'), str) and data['locator'].strip(),
            '维度证据须给出文件内定位')
    book.file(data['file'])
    return {'file': data['file'], 'locator': data['locator']}


def first_proofs(pair, group, facts, criterion=None):
    evidence = facts[group]['first'].get('criterion_proof')
    if evidence is not None:
        return [evidence[criterion-1]] if criterion is not None else evidence
    return [dict(file=f, locator=f'{group} 首次独立验收') for f in pair[group]['first']['proof']]


def rule_results(book, plan, task, pair, facts, report, identity, version):
    rules = pair['diagnosis'].get('rules')
    require(isinstance(rules, dict) and set(rules) == {rule['id'] for rule in task['rules']},
            '每个预登记规则均须逐项核实查找与应用')
    b = facts['B']
    log = pair['B']['first']['log']
    outputs = None
    phase = '最终' if version >= 4 else '首次'
    for rule in task['rules']:
        data = rules[rule['id']]
        index = rule['criterion'] - 1
        label = f"{task['id']} 第{pair['repeat']}对 · {rule['section']} · {rule['id']}"
        quote = rule['quote'].strip().replace('\r\n', '\n')
        lines = [item['line'] for item in b['reads'] if quote in item['snippet'].replace('\r\n', '\n')]
        found = min(lines, default=None)
        searches = data['search_lines'] if 'find' in task['dimensions'] else data.get('search_lines')
        require(searches is None or isinstance(searches, list) and all(type(n) is int for n in searches)
                and searches == sorted(set(searches)), 'search_lines 须为按行号去重的原生检索返回或 null')
        if searches:
            adapter = adapter_for(plan)
            if outputs is None:
                outputs = adapter.events(book.file(log).read_bytes())
            require(all(b['first']['input_lines'][0] < n <= len(outputs) and (found is None or n < found)
                        and adapter.tool_output(outputs[n-1]) for n in searches),
                    '检索次数须逐次对应发题后、首次命中前的原生工具返回')
        refs = [dict(file=log, locator=f'L{n}') for n in (searches or [])]
        if found is not None:
            refs.append(dict(file=log, locator=f'L{found}'))
        elif not refs:
            refs.append(dict(file=log, locator=f'B {phase}会话记录'))
        search_summary = '相关检索次数未知' if searches is None else f'此前相关检索 {len(searches)} 次'
        if 'find' in task['dimensions']:
            report['find']['rows'].append(dict(
                task=label, rule=rule['id'], section=rule['section'], quote=rule['quote'], criterion=index+1, read_line=found,
                searches_before_hit=len(searches) if found is not None and searches is not None else None,
                search_lines=searches, observation=f'首次返回原文 L{found}，{search_summary}' if found is not None
                else f'截至{phase}交付未证实取得原文，{search_summary}', proof=refs,
                action='结合检索词核对章节标题、索引和入口。' if searches or found is None else '直接取得原文。', **identity))
        if 'apply' not in task['dimensions']:
            continue
        a_check = facts['A']['first']['checks'][index]
        b_check = b['first']['checks'][index]
        misuse = data.get('misuse')
        refs = list(refs) + first_proofs(pair, 'A', facts, index+1) + first_proofs(pair, 'B', facts, index+1)
        application = '未证实阅读'
        if found is not None:
            application = {True: '已读且用对', False: '已读但该项未通过', None: '已读，应用未知'}[b_check]
        if misuse is not None:
            require(found is not None and b_check is False and pair['B']['first']['delivery'] is not None
                    and isinstance(misuse, dict) and isinstance(misuse.get('detail'), str) and misuse['detail'].strip(),
                    '读后用错须有原文、首次交付、失败验收项及具体错例')
            sources = pair['B']['first']['proof'] + [r['file'] for r in first_proofs(pair, 'B', facts, index+1)]
            require(misuse.get('file') in sources, '读后用错须引用 B 首次独立验收证据')
            refs.append(reference(book, misuse))
            application = '已读且用错'
        report['apply']['rows'].append(dict(
            task=label, rule=rule['id'], section=rule['section'], criterion=index+1, read_line=found,
            outcome=application, A=a_check, B=b_check,
            observation=f"验收 {index+1}：A {CHECK[a_check]}，B {CHECK[b_check]}。{application}。"
                        + (misuse['detail'] if misuse else ''),
            action='针对错例核对触发条件、操作顺序或反例。' if misuse else '', proof=refs, **identity))


def gap_result(book, plan, task, pair, facts, report, identity):
    gap = pair['diagnosis']['gap']
    status = gap['status']
    quotes = gap['quotes']
    require(status in GAPS and all(isinstance(gap.get(k), str) and gap[k].strip() for k in ('section', 'detail')),
            '指南核查须有分类、章节及独立核实说明')
    require(isinstance(quotes, list) and all(isinstance(q, str) and q.strip() for q in quotes)
            and len(quotes) == len(set(quotes)), '指南核查 quotes 须为不同的原句')
    source = plan.get('guide_text', plan['guide'])
    text = book.file(source).read_text(encoding='utf-8-sig')
    minimum = 0 if status in ('missing', 'unknown') else 1
    if status == 'conflict':
        minimum = 2
    require(len(quotes) >= minimum and all(q in text for q in quotes), '核查分类须有相应条数的冻结指南原句')
    ref = reference(book, gap['proof'])
    proof_path = book.file(ref['file'])
    candidate = [pair[g]['first'][k] for g in 'AB' for k in ('log', 'delivery')]
    dependent = ['plan.json', 'results.json', plan['guide'], source] + candidate
    require(all(proof_path != (book.root/name).resolve() for name in dependent if name is not None),
            '指南缺项或错项须使用独立业务依据核实')
    criterion = task['gap']['criterion']
    a, b = (facts[g]['first']['checks'][criterion-1] for g in 'AB')
    refs = [ref, dict(file=source, locator=gap['section'])]
    if plan['protocol'] >= 6:
        for group in 'AB':
            refs.extend(first_proofs(pair, group, facts, criterion))
    report['gap']['rows'].append(dict(
        task=f"{task['id']} 第{pair['repeat']}对 · {gap['section']}", section=gap['section'], criterion=criterion,
        basis=task['gap']['basis'], classification=status, quotes=quotes, A=a, B=b,
        observation=f"{GAPS[status]}。验收 {criterion}：A {CHECK[a]}，B {CHECK[b]}。依据：{task['gap']['basis']}。"
                    + ' '.join('“'+q+'”' for q in quotes),
        action=gap['detail'], proof=refs, **identity))


def compare_boundaries(sides, samples, report, version):
    if not sides:
        return
    positive, negative = sorted(sides, key=lambda t: t['boundary']['case'] != 'applies')
    for repeat in range(1, min(t.get('repeats', 1) for t in sides) + 1):
        cases = [samples.get((t['id'], repeat)) for t in (positive, negative)]
        identity = dict(task_ids=[positive['id'], negative['id']], repeat=repeat) if version >= 2 else {}
        if not any(cases):
            continue
        checks = {}
        refs = []
        for group in 'AB':
            checks[group] = []
            for t, sample in zip((positive, negative), cases):
                value = None
                if sample is not None:
                    pair, facts = sample
                    value = facts[group]['first']['checks'][t['boundary']['criterion']-1]
                    refs.extend(first_proofs(pair, group, facts, t['boundary']['criterion']))
                checks[group].append(value)
        report['boundary']['rows'].append(dict(
            task=f"{positive['id']} / {negative['id']} 第{repeat}对 · {positive['boundary']['rule']}",
            checks=checks, observation=f"适用「{positive['boundary']['condition']}」，"
                        f"不适用「{negative['boundary']['condition']}」。" +
                        '；'.join(f'{g} 正例{CHECK[v[0]]}、反例{CHECK[v[1]]}' for g,v in checks.items()),
            action='结合正反例分别核对规则的触发条件与例外。', proof=refs, **identity))


def repeated_results(tasks, samples, report, version=1):
    for task in tasks:
        if task.get('repeats', 1) < 2:
            continue
        counts = {'B': 0, 'tie': 0, 'A': 0}
        refs, scores = [], []
        for repeat in range(1, task['repeats'] + 1):
            sample = samples.get((task['id'], repeat))
            if sample is None:
                continue
            pair, facts = sample
            a, b = (facts[g]['first']['checks'] for g in 'AB')
            refs.extend(first_proofs(pair, 'A', facts) + first_proofs(pair, 'B', facts))
            if None in a or None in b:
                scores.append(dict(repeat=repeat, A=None, B=None))
                continue
            x, y = a.count(True), b.count(True)
            scores.append(dict(repeat=repeat, A=x, B=y))
            if x == y:
                counts['tie'] += 1
            elif y > x:
                counts['B'] += 1
            else:
                counts['A'] += 1
        enough = sum(counts.values()) >= 2
        directions = sum(value > 0 for value in counts.values())
        result = '样本不足'
        if enough:
            result = '方向一致' if directions == 1 else '方向有变化'
        phase = '最终交付' if version >= 4 else '首份交付'
        report['stability']['rows'].append(dict(
            task=task['id'], scores=scores, counts=counts, comparable=sum(counts.values()), outcome=result,
            observation=f"按{phase}通过项数，B 胜 {counts['B']}、平 {counts['tie']}、A 胜 {counts['A']}。{result}。",
            action='至少需要同一题两次完整可判定的独立配对。' if not enough else '', proof=refs))


def summarize(report):
    find = report['find']
    rows = find['rows']
    if rows:
        found = sum(r['read_line'] is not None for r in rows)
        find['summary'] = f'共 {len(rows)} 个规则观察项，证实取得原文 {found} 项，未证实 {len(rows)-found} 项。'
    apply = report['apply']
    if apply['rows']:
        sections = {}
        for r in apply['rows']:
            counts = sections.setdefault(r['section'], {'correct': 0, 'wrong': 0, 'other': 0})
            field = {'已读且用对': 'correct', '已读且用错': 'wrong'}.get(r['outcome'], 'other')
            counts[field] += 1
        apply['sections'] = sections
        apply['summary'] = '。'.join(f"{s}：已读且应用可判 {c['correct'] + c['wrong']} 项，其中明确误用 {c['wrong']} 项，"
                                    f"其余观察 {c['other']} 项" for s, c in sections.items()) + '。'
    gap = report['gap']
    if gap['rows']:
        issues = sorted({r['basis'] for r in gap['rows'] if r['classification'] not in ('covered','unknown')})
        gap['issues'] = issues
        unknown = sum(r['classification'] == 'unknown' for r in gap['rows'])
        gap['summary'] = f'按预登记独立业务依据去重，证实需补充或修正的规则 {len(issues)} 项，另有 {unknown} 次核查未能判定。'
    boundary = report['boundary']
    if boundary['rows']:
        groups = {}
        for group in 'AB':
            observed = [r['checks'][group] for r in boundary['rows'] if None not in r['checks'][group]]
            groups[group] = dict(both=sum(all(v) for v in observed), observed=len(observed))
        boundary['groups'] = groups
        boundary['summary'] = '。'.join(f"{g} 组双例均通过 {v['both']} 对，双例可判 {v['observed']} 对"
                                       for g, v in groups.items()) + '。'
    stability = report['stability']
    if stability['rows']:
        sufficient = [r for r in stability['rows'] if r['comparable'] >= 2]
        same = sum(r['outcome'] == '方向一致' for r in sufficient)
        stability['summary'] = f'有两次完整可比配对的题目 {len(sufficient)} 道，其中观察方向一致 {same} 道。'


def evaluate_dimensions(book, plan, results, runs, through=None, version=1):
    """runs 中只取已通过聊天、原生阅读及首份交付证据校验的配对。"""
    if plan.get('protocol', 1) < 4 or 'previous_report_sha256' in plan:
        return {}
    tier = plan['tier']
    through = tier if through is None else through
    require(through in (3, 6, 9) and through <= tier, '评估档位无效')
    tasks = plan['tasks'][:through]
    thresholds = (6, 6, 6, 9, 9) if plan['protocol'] >= 5 else (3, 3, 6, 6, 9)
    report = {}
    for key, threshold in zip(DIMENSIONS, thresholds):
        status = '已核查'
        if through < threshold:
            status = '尚未运行' if tier >= threshold else '本档未安排'
        report[key] = dict(status=status, summary='', rows=[])
    raw = {(p['task'], p['repeat']): p for p in results['pairs']}
    samples = {}
    for task in tasks:
        for facts in runs.get(task['id'], []):
            repeat = facts['repeat']
            if through < 9 and repeat != 1:
                continue
            key = task['id'], repeat
            pair = raw[key]
            if version >= 4:
                pair = {**pair, **{g: dict(pair[g], first=pair[g].get('final', pair[g]['first'])) for g in 'AB'}}
                facts = {**facts, **{g: dict(facts[g], first=facts[g]['final']) for g in 'AB'}}
            samples[key] = pair, facts
            identity = dict(task_id=task['id'], repeat=repeat) if version >= 2 else {}
            if {'find', 'apply'}.intersection(task['dimensions']):
                rule_results(book, plan, task, pair, facts, report, identity, version)
            if 'gap' in task['dimensions']:
                gap_result(book, plan, task, pair, facts, report, identity)
    if report['boundary']['status'] == '已核查':
        sides = [t for t in tasks if 'boundary' in t['dimensions']]
        if plan['protocol'] >= 5:
            sides = [tasks[4], tasks[6]]
        compare_boundaries(sides, samples, report, version)
    if through >= 9:
        repeated_results(tasks, samples, report, version)
    for dimension in report.values():
        if dimension['status'] == '已核查' and not dimension['rows']:
            dimension['status'] = '无有效样本'
    summarize(report)
    return report
