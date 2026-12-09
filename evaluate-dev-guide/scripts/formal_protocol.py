"""正式轮各档的业务出题和独立复测约定。"""
from adapter_loader import require

BASE_DIMENSIONS = {
    'first_delivery': '首次交付正确性', 'independence': '独立完成能力', 'feedback': '人工反馈成本',
    'knowledge': '指南知识应用', 'resources': '时间和资源消耗',
}
SLOT_FOCUS = (
    ('first_delivery',), ('independence', 'feedback'), ('knowledge', 'resources'),
    ('find',), ('apply',), ('gap',), ('boundary',), ('stability',), ('stability',),
)
ACTIVE_BASE_DIMENSIONS = {
    'first_delivery': '首次交付正确性', 'independence': '独立完成能力',
    'knowledge': '指南知识应用', 'transfer': '规则迁移能力',
}
ACTIVE_SLOT_FOCUS = (
    ('first_delivery',), ('independence',), ('knowledge',),
    ('find',), ('apply',), ('gap',), ('boundary',), ('stability',), ('stability',),
)


def extension_indices(task):
    return [i for i, source in enumerate(task.get('criterion_sources', ())) if source['type'] == 'extension']


def slot_focus(task, slot, version=1):
    if version == 1:
        return list(SLOT_FOCUS[slot - 1])
    focus = list(ACTIVE_SLOT_FOCUS[slot - 1])
    if slot <= 3 and extension_indices(task):
        focus.append('transfer')
    return focus


def slot_dimensions(task, repeat, version=1):
    if version == 1:
        return list(task['dimensions']) + (['stability'] if repeat > 1 else [])
    dimensions = ['first_delivery', 'independence']
    if task['points']:
        dimensions.append('knowledge')
    if extension_indices(task):
        dimensions.append('transfer')
    dimensions.extend(key for key in ('find', 'apply', 'gap') if key in task['dimensions'])
    if 'boundary' in task and repeat == 1:
        dimensions.append('boundary')
    if task.get('repeats', 1) > 1:
        dimensions.append('stability')
    return dimensions


def scheduled_pairs(plan):
    tasks = plan['tasks']
    first = [(task['id'], 1) for task in tasks]
    repeats = [(task['id'], 2) for task in tasks if task.get('repeats', 1) == 2]
    return first + repeats


def _text(item, field):
    return isinstance(item.get(field), str) and bool(item[field].strip())


def _criterion(item, task):
    index = item.get('criterion')
    required = task.get('required', range(1, len(task['criteria']) + 1))
    require(type(index) is int and index in required, f"{task['id']} 须关联从 1 开始的必过验收项编号")


def check_formal_plan(plan, guide):
    tier = plan.get('tier')
    tasks = plan['tasks']
    ten = plan['protocol'] >= 5
    require(type(tier) is int and tier in (3, 6, 9), '常规正式轮须选择 tier=3、6 或 9')
    total = min(tier, 7 if ten else 6)
    require(len(tasks) == total, f'{tier} 轮须登记 {total} 道不同业务题')
    if plan['protocol'] >= 6:
        first = tasks[:3]
        require({t['scenario']['kind'] for t in first} == {'feature', 'defect'},
                '前三题须覆盖模块的需求开发与缺陷修复')
        sources = {task['criterion_sources'][i-1]['type'] for task in first
                   for i in task.get('required', range(1, len(task['criteria']) + 1))}
        require({'guide', 'extension', 'business'} <= sources, '前三题的必过项须覆盖指南明文、指南延伸和独立业务规则')
    prompts = {' '.join(t['prompt'].split()) for t in tasks}
    require(len(prompts) == len(tasks), '不同业务题不能复用相同题面，原题复测通过 repeats 登记')
    require(sum(t.get('repeats', 1) for t in tasks) == tier, f'{tier} 轮的 A/B 配对数与预登记不符')
    repeats = [i for i, t in enumerate(tasks) if t.get('repeats', 1) > 1]
    if tier == 9:
        require(len(repeats) == tier - total and min(repeats) < 3 <= max(repeats) < 6,
                f'最后 {tier-total} 轮须从前两个阶段预选不同原题，各独立重复一次')
    guide_text = guide.read_text(encoding='utf-8-sig')
    boundaries = []
    expected_dimensions = [{'find', 'apply'}] * 3 + [{'gap'}, {'boundary'}, {'boundary'}]
    if ten:
        expected_dimensions = [set(BASE_DIMENSIONS).union(focus) for focus in SLOT_FOCUS[:total]]
        if plan['protocol'] == 6 and all(isinstance(task.get('dimensions'), list)
                                         and 'feedback' not in task['dimensions']
                                         and 'resources' not in task['dimensions'] for task in tasks):
            base = set(ACTIVE_BASE_DIMENSIONS) - {'transfer'}
            expected_dimensions = [
                base.union(ACTIVE_SLOT_FOCUS[i], ['transfer'] if extension_indices(task) else [])
                for i, task in enumerate(tasks)
            ]
    for i, (task, expected) in enumerate(zip(tasks, expected_dimensions)):
        dimensions = task.get('dimensions')
        require(isinstance(dimensions, list) and all(isinstance(d, str) for d in dimensions)
                and len(dimensions) == len(expected) and set(dimensions) == expected,
                f"{task['id']} 出题维度无效，本阶段须覆盖 {', '.join(sorted(expected))}")
        rules = task.get('rules', [])
        require(isinstance(rules, list) and (rules or not expected.intersection({'find', 'apply', 'boundary'})),
                f"{task['id']} 须登记适用规则、指南原文及必过项")
        needs_points = ten and 'gap' not in expected and (plan['protocol'] == 5 or i >= 2)
        if needs_points:
            require(task['points'], f"{task['id']} 须预登记适用知识点")
        by_id = {}
        for rule in rules:
            require(isinstance(rule, dict) and all(_text(rule, k) for k in ('id', 'section', 'quote')),
                    f"{task['id']} 指南规则须登记 id、section 和 quote")
            require(rule['id'] not in by_id, f"{task['id']} 规则 id 重复")
            require(rule['quote'].strip().replace('\r\n', '\n') in guide_text, f"{task['id']} 规则引文未在冻结指南找到")
            _criterion(rule, task)
            by_id[rule['id']] = rule
        if 'gap' in dimensions:
            gap = task.get('gap')
            require(isinstance(gap, dict) and _text(gap, 'basis'), f"{task['id']} 须登记核查指南缺漏或冲突的独立业务依据")
            _criterion(gap, task)
        if 'boundary' in dimensions or (ten and tier == 9 and i == 4):
            boundary = task.get('boundary')
            require(isinstance(boundary, dict) and _text(boundary, 'condition') and _text(boundary, 'rule')
                    and boundary['rule'] in by_id and boundary.get('case') in ('applies', 'exempt'),
                    f"{task['id']} 边界题须登记规则、适用或豁免分支及触发条件")
            _criterion(boundary, task)
            rule = by_id[boundary['rule']]
            require(boundary['criterion'] == rule['criterion'], f"{task['id']} 边界分支须对应同一条规则的必过项")
            boundaries.append((rule, boundary))
    if boundaries:
        (rule_a, case_a), (rule_b, case_b) = boundaries
        require(all(rule_a[k] == rule_b[k] for k in ('id', 'section', 'quote'))
                and case_a['case'] != case_b['case'] and case_a['condition'].strip() != case_b['condition'].strip()
                and (not ten or case_a['case'] == 'applies'),
                '边界对照须对同一规则分别登记不同条件下的适用与豁免案例')
