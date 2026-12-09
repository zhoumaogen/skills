"""用正式 A/B 记录计算各阶段的开发指南评分。"""
from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction
from statistics import mean

from formal_protocol import BASE_DIMENSIONS, extension_indices, scheduled_pairs, slot_dimensions

LEGACY_GRADE_BANDS = ((81, 'S'), (61, 'A'), (41, 'B'), (21, 'C'), (0, 'D'))
GRADE_BANDS = ((95, 'S'), (80, 'A'), (60, 'B'), (21, 'C'), (0, 'D'))
RATING_VERSION = 7


def grade_for(score, version=RATING_VERSION):
    bands = LEGACY_GRADE_BANDS if version == 1 else GRADE_BANDS
    return next(grade for minimum, grade in bands if score >= minimum)


def cost_credit(a, b):
    if b < a * 0.95:
        return 1
    if b > a * 1.05:
        return 0
    return 0.5


def resource_credit(runs):
    time_rates, token_rates = [], []
    matched = metered = 0
    for pairs in runs.values():
        times, tokens = [], []
        for pair in pairs:
            a, b = (pair[g]['final'] for g in 'AB')
            if not (a['passed'] and b['passed']):
                continue
            matched += 1
            times.append(cost_credit(a['seconds'], b['seconds']))
            usage = [stage['usage'] or {} for stage in (a, b)]
            if all(u.get(k) is not None for u in usage for k in ('input', 'output')):
                totals = [u['input'] + u['output'] for u in usage]
                tokens.append(cost_credit(*totals))
                metered += 1
        if times:
            time_rates.append(mean(times))
            # token 未测得的配对留在分母，只累计有实测依据的分。
            token_rates.append(sum(tokens) / len(times))
    if not matched:
        return None, '没有双方均在预算内成功的配对。'
    time_points = 5 * mean(time_rates)
    token_points = 5 * mean(token_rates)
    return (time_points + token_points) / 10, (
        f'双方均成功 {matched} 对。用时 {time_points:.2f}/5 分，token {token_points:.2f}/5 分'
        f'（双方用量可比 {metered}/{matched} 对）。')


def legacy_rating(dimensions, runs, through):
    """单项先取到百分位，按原分相加。从 3、6、9 对分别开放 5、8、10 项。"""
    valid = sum(len(pairs) for pairs in runs.values())
    items = {}

    def add(key, rate, rule, evidence=None):
        points = None
        if rate is not None:
            points = float((Decimal(str(rate)) * 10).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
        items[key] = dict(points=points, rule=rule,
                          evidence=evidence or dimensions[key]['summary'] or '本阶段无有效样本。')

    rates = dict.fromkeys(BASE_DIMENSIONS)
    if valid:
        rates['first_delivery'] = dimensions['first_delivery']['groups']['B']['first_pct'] / 100
        independent = dimensions['independence']['groups']['B']
        rates['independence'] = (independent['zero_pct'] + independent['success_pct']) / 200
        delta = dimensions['feedback']['median_rounds']
        if delta is not None:
            rates['feedback'] = 0.5 if delta == 0 else float(delta > 0)
        knowledge = dimensions['knowledge']['groups']['B']
        if knowledge['applicable']:
            rates['knowledge'] = knowledge['confirmed'] / knowledge['applicable']
    rates['resources'], cost_evidence = resource_credit(runs)
    add('first_delivery', rates['first_delivery'], '按题等权的 B 组首次验收项通过率 × 10。')
    add('independence', rates['independence'], 'B 组零介入通过率和限额内成功率各占 5 分。')
    add('feedback', rates['feedback'], '双方成功时比较介入轮数。B 较少、持平、较多分别得 10、5、0 分。')
    add('knowledge', rates['knowledge'], 'B 组首次交付中已证实的指南知识点命中率 × 10。')
    add('resources', rates['resources'], '双方成功时比较最终有效用时与总 token，各占 5 分。差异在 ±5% 以内按持平计半分。', cost_evidence)

    def observation(key, outcomes, rule):
        total = len(outcomes)
        known = total - outcomes.count(None)
        confirmed = outcomes.count(True)
        evidence = f'符合 {confirmed}/{total} 项，其中 {total-known} 项证据不足。' if total else '本阶段无有效样本。'
        add(key, confirmed / total if known else None, rule, evidence)

    if through >= 6:
        observation('find', [True if r['read_line'] is not None else None for r in dimensions['find']['rows']],
                    'B 首次交付前可核实已取得指南原文的规则占比 × 10。')
        applications = [r['B'] if r['read_line'] is not None else None for r in dimensions['apply']['rows']]
        observation('apply', applications, 'B 首次交付前已读到原文且对应业务验收项通过的规则占比 × 10。')
        coverage = [r['classification'] for r in dimensions['gap']['rows']]
        observation('gap', [None if status == 'unknown' else status == 'covered' for status in coverage],
                    '经独立业务依据核实，指南已正确覆盖的检查项占比 × 10。')
    if through == 9:
        boundaries = [r['checks']['B'] for r in dimensions['boundary']['rows']]
        observation('boundary', [all(checks) if None not in checks else None for checks in boundaries],
                    'B 对同一规则的适用正例、豁免反例都通过的比例 × 10。')
        repeats = dimensions['stability']['rows']
        observation('stability', [r['counts']['B'] == r['comparable'] if r['comparable'] >= 2 else None for r in repeats],
                    '预选复测题中，B 首次交付通过项数连续两次高于 A 的题目占比 × 10。')

    cap = len(items) * 10
    # 排除的槽位可结案，但不能靠它们进入更高的评分档。
    evidence_cap = next(limit for end, limit in ((0, 0), (3, 50), (6, 80), (9, 100)) if valid <= end)
    score = grade = None
    if valid:
        total = sum((Decimal(str(item['points'])) for item in items.values() if item['points'] is not None), Decimal(0))
        score = min(cap, evidence_cap, int(total.quantize(Decimal('1'), rounding=ROUND_HALF_UP)))
        grade = grade_for(score, 1)
    return dict(version=1, through=through, valid_pairs=valid, score=score, max_score=100,
                grade=grade, stage_cap=cap, stage_max_grade=grade_for(cap, 1), evidence_cap=evidence_cap, dimensions=items)


BUSINESS_RULES = {
    'first_delivery': '首次交付通过的验收项占比。',
    'independence': 'B 组在预设预算内完成业务验收的比例。',
    'knowledge': '首次交付已证实命中的适用指南知识点占比。',
    'transfer': '首次交付通过的指南延伸验收项占比。',
    'find': '首次交付前有原文阅读记录的预登记规则占比。',
    'apply': '首次交付前已读到原文且通过对应验收项的规则占比。',
    'gap': '独立业务依据核实为指南已正确覆盖的检查项占比。',
    'boundary': '同一条规则的适用与豁免两个场景均通过。',
    'stability': '同题原测与独立复测中，B 组首次交付通过项数均高于 A 组。',
}
DIMENSION_WEIGHT = Fraction(100, len(BUSINESS_RULES))
COMPONENT_WEIGHTS = dict(business=Fraction(4, 5), feedback=Fraction(1, 15),
                         input=Fraction(1, 15), time=Fraction(1, 15))


def rounded(value, places=0):
    """在发布精度上四舍五入，直接使用原始分数的分子和分母。"""
    scaled = value * 10**places
    integer = (2 * scaled.numerator + scaled.denominator) // (2 * scaled.denominator)
    return integer / 10**places if places else integer


def cost_ratio(a, b):
    if a is None or a <= 0 or b is None:
        return None
    return Fraction(str(b)) / Fraction(str(a))


def ratio_credit(ratio):
    if ratio is None:
        return 0
    # B/A 从 60% 增至 140% 时，效率得分从 1 线性降到 0。
    return min(1, max(0, (7 - 5 * ratio) / 4))


def round_cost(task_id, pair):
    stages = {}
    for group in 'AB':
        stage = pair[group]['final']
        stages[group] = dict(passed=stage['passed'], interventions=stage['interventions'],
                             input=(stage['usage'] or {}).get('input'), seconds=stage['seconds'])
    a, b = stages['A'], stages['B']
    inputs = cost_ratio(a['input'], b['input'])
    time = cost_ratio(a['seconds'], b['seconds'])
    matched = a['passed'] and b['passed']
    independent = b['passed'] and b['interventions'] == 0
    feedback = 0
    if independent or (matched and b['interventions'] < a['interventions']):
        feedback = 1
    elif matched and b['interventions'] == a['interventions']:
        feedback = Fraction(1, 2)
    credits = dict(feedback=feedback, input=ratio_credit(inputs) if matched else 0,
                   time=ratio_credit(time) if matched else 0)
    eligible = bool(matched and independent and inputs is not None and inputs <= Fraction(3, 5)
                    and time is not None and time <= Fraction(3, 5))
    row = dict(task=task_id, repeat=pair['repeat'], **stages,
               input_ratio=float(inputs) if inputs is not None else None,
               time_ratio=float(time) if time is not None else None,
               credits={k: float(v) for k, v in credits.items()}, s_eligible=eligible)
    return row, credits


def pass_rate(observations):
    if not any(outcome is not None for outcome in observations):
        return None
    return Fraction(observations.count(True), len(observations))


def business_result(key, task, pair, dimensions):
    b = pair['B']
    if key == 'first_delivery':
        return pass_rate(b['first']['checks'])
    if key == 'independence':
        return int(b['final']['passed'])
    if key == 'knowledge':
        return pass_rate([None if hit is None else isinstance(hit, str) for hit in b['hits']])
    if key == 'transfer':
        return pass_rate([b['first']['checks'][i] for i in extension_indices(task)])
    rows = dimensions[key]['rows']
    task_id, repeat = task['id'], pair['repeat']
    if key == 'stability':
        return pass_rate([r['counts']['B'] == r['comparable'] if r['comparable'] >= 2 else None
                          for r in rows if r['task'] == task_id])
    if key == 'boundary':
        checks = [r['checks']['B'] for r in rows if task_id in r['task_ids'] and repeat == r['repeat']]
        return pass_rate([all(values) if None not in values else None for values in checks])
    rows = [r for r in rows if r['task_id'] == task_id and r['repeat'] == repeat]
    if key == 'find':
        return pass_rate([True if r['read_line'] is not None else None for r in rows])
    if key == 'apply':
        return pass_rate([r['B'] if r['read_line'] is not None else None for r in rows])
    return pass_rate([None if r['classification'] == 'unknown' else r['classification'] == 'covered' for r in rows])


def measured_savings(ratio):
    return min(1, max(0, (1 - ratio) / Fraction(2, 5))) if ratio is not None else 0


def recalibrated_components(pair, row, version):
    checks = pair['B']['final']['checks']
    a_rate = pass_rate(pair['A']['final']['checks']) or Fraction(0)
    b_rate = pass_rate(checks) or Fraction(0)
    relative = b_rate * (1 + b_rate - a_rate) / 2
    business = (8 if version >= 7 else 9) * b_rate + relative
    deduction = 0
    savings = dict(feedback=0, input=0, time=0)
    a, b = row['A'], row['B']
    if version >= 6:
        intervention_deduction = min(Fraction(1), Fraction(b['interventions'], 2))
        row['intervention_deduction'] = rounded(intervention_deduction, 2)
        deduction += intervention_deduction
    if a['passed'] and b['passed']:
        intervention_ratio = cost_ratio(a['interventions'], b['interventions'])
        if intervention_ratio is not None:
            savings['feedback'] = min(1, max(0, 1 - intervention_ratio))
        for name, field in (('input', 'input'), ('time', 'seconds')):
            ratio = cost_ratio(a[field], b[field])
            if ratio is not None:
                savings[name] = measured_savings(ratio)
                deduction += min(1, max(0, ratio - 1))
    deduction = min(business, deduction)
    row.update(passed_checks=checks.count(True), total_checks=len(checks),
               relative_business_points=rounded(relative, 2), cost_deduction=rounded(Fraction(deduction), 2),
               credits={name: float(value) for name, value in savings.items()})
    return business - deduction, savings


def overall_components(rounds, s_eligible):
    completion = sum(row['B']['passed'] for row in rounds)
    independent = sum(row['B']['passed'] and row['B']['interventions'] == 0 for row in rounds)
    components = dict(completion=Fraction(completion, 9), feedback=Fraction(independent, 9),
                      benchmark=Fraction(6 if s_eligible else 0))
    matched = [row for row in rounds if row['A']['passed'] and row['B']['passed']]
    for name, key in (('input', 'input'), ('time', 'seconds')):
        values = [(row['A'][key], row['B'][key]) for row in matched]
        comparable = [(a, b) for a, b in values if a is not None and a > 0 and b is not None]
        a_total = sum(Fraction(str(a)) for a, _ in comparable)
        b_total = sum(Fraction(str(b)) for _, b in comparable)
        components[name] = Fraction(len(comparable), 9) * measured_savings(cost_ratio(a_total, b_total))
    return components


def per_round_rating(runs, through, plan, version):
    pairs = {(task_id, pair['repeat']): pair for task_id, group in runs.items() for pair in group}
    scored = []
    for slot in scheduled_pairs(plan)[:through]:
        pair = pairs.get(slot)
        if pair is None:
            continue
        task_id, _ = slot
        row, credits = round_cost(task_id, pair)
        checks = pair['B']['final']['checks']
        if version >= 5:
            business, credits = recalibrated_components(pair, row, version)
        else:
            business = 10 * (pass_rate(checks) or Fraction(0))
        scored.append((row, business, credits))

    valid = len(scored)
    s_eligible = valid == 9 and all(row['s_eligible'] for row, _, _ in scored)
    if version >= 7:
        savings_weight = Fraction(1, 3)
        completion_bonus = Fraction(0)
    elif version >= 5:
        # 保留 6 分仅用于完整评估同时满足三项逐项条件的情况。
        savings_weight = Fraction(4, 27)
        completion_bonus = Fraction(6, 27) if s_eligible else Fraction(0)
    else:
        savings_weight = Fraction(10, 27)
        completion_bonus = Fraction(0)
    rounds = []
    business_total = Fraction(0)
    bonus_total = Fraction(0)
    for row, business, credits in scored:
        bonus_parts = {name: savings_weight * credit + completion_bonus for name, credit in credits.items()}
        bonus = sum(bonus_parts.values())
        business_total += business
        bonus_total += bonus
        row.update(business_points=rounded(business, 2), bonus_points=rounded(bonus, 2),
                   bonus_parts={name: rounded(points, 2) for name, points in bonus_parts.items()},
                   points=rounded(business + bonus, 2))
        rounds.append(row)

    cap = rounded(Fraction((94 if version >= 5 and through < 9 else 100) * through, 9), 2)
    evidence_cap = rounded(Fraction((94 if version >= 5 and not s_eligible else 100) * valid, 9), 2)
    item_score = business_total + bonus_total
    overall_score = Fraction(0)
    extra = {}
    if version >= 7:
        components = overall_components(rounds, s_eligible)
        overall_score = sum(components.values())
        extra = dict(item_score=rounded(item_score, 2),
                     overall_bonus=dict(points=rounded(overall_score, 2), max_points=10,
                                        components={key: rounded(value, 2) for key, value in components.items()}))
        cap = rounded(Fraction(94 * through, 9) + (6 if through == 9 else 0), 2)
        evidence_cap = rounded(Fraction(94 * valid, 9) + (6 if s_eligible else 0), 2)
    raw_score = rounded(item_score + overall_score, 2) if valid else None
    score = raw_score
    if valid and version == 4:
        score = min(raw_score, evidence_cap, 100 if s_eligible else 94.99)
    return dict(version=version, through=through, valid_pairs=valid, score=score, raw_score=raw_score, max_score=100,
                grade=grade_for(score) if valid else None, stage_cap=cap, stage_max_grade=grade_for(cap),
                evidence_cap=evidence_cap, s_eligible=s_eligible, dimensions={}, rounds=rounds,
                business=dict(points=rounded(business_total, 2), max_points=81 if version >= 7 else 90),
                bonus=dict(points=rounded(bonus_total, 2), max_points=9 if version >= 7 else 10), **extra)


def guide_rating(dimensions, runs, through, version=RATING_VERSION, plan=None):
    """按归档使用的版本计算阶段评分。"""
    if version == 1:
        return legacy_rating(dimensions, runs, through)
    if plan is None or version not in (2, 3, 4, 5, 6, 7):
        raise ValueError('正式评分须提供冻结计划和受支持的评分版本')
    if version >= 4:
        return per_round_rating(runs, through, plan, version)
    dimension_weight = DIMENSION_WEIGHT if version == 2 else Fraction(10)
    dimension_count = {3: 4, 6: 7, 9: 9}[through]
    samples = {key: {} for key in list(BUSINESS_RULES)[:dimension_count]}
    pairs = {(task_id, p['repeat']): p for task_id, group in runs.items() for p in group}
    tasks = {t['id']: t for t in plan['tasks']}
    rounds = []
    for slot in scheduled_pairs(plan)[:through]:
        if slot not in pairs:
            continue
        task_id, repeat = slot
        task, pair = tasks[task_id], pairs[slot]
        row, credits = round_cost(task_id, pair)
        rounds.append(row)
        for key in slot_dimensions(task, repeat, version=2):
            if key not in samples:
                continue
            business = business_result(key, task, pair, dimensions)
            components = dict(business=business, **{k: v if business else 0 for k, v in credits.items()})
            samples[key].setdefault(task_id, []).append(components)

    items = {}
    total = Fraction(0)
    for key, tasks_data in samples.items():
        observations = [obs for repeats in tasks_data.values() for obs in repeats]
        known = sum(obs['business'] is not None for obs in observations)
        components = dict.fromkeys(COMPONENT_WEIGHTS)
        points = None
        if known:
            for name, weight in COMPONENT_WEIGHTS.items():
                by_task = [sum(Fraction(obs[name] or 0) for obs in repeats) / len(repeats)
                           for repeats in tasks_data.values()]
                components[name] = dimension_weight * weight * mean(by_task)
            points = sum(components.values())
            total += points
        items[key] = dict(points=rounded(points, 2) if points is not None else None,
                          max_points=rounded(dimension_weight, 2), rule=BUSINESS_RULES[key],
                          evidence=f'涉及 {len(tasks_data)} 道题、{len(observations)} 轮，业务结果可判定 {known} 轮。',
                          components={k: rounded(v, 2) if v is not None else None for k, v in components.items()})
    valid = len(rounds)
    cap = rounded(dimension_weight * dimension_count)
    # 三批新增 4、3、2 个维度，各批的有效配对平摊新增额度。
    unlocked = (Fraction(min(valid, 3) * 4, 3) + max(0, min(valid - 3, 3))
                + Fraction(max(0, valid - 6) * 2, 3))
    evidence_cap = rounded(dimension_weight * unlocked)
    s_eligible = valid == 9 and all(row['s_eligible'] for row in rounds)
    raw_score = rounded(total) if valid else None
    score = min(raw_score, evidence_cap, 100 if s_eligible else 94) if valid else None
    bonus = {}
    if version == 3:
        eligible_rounds = sum(row['s_eligible'] for row in rounds)
        bonus_points = Fraction(10 * eligible_rounds, 9)
        bonus = dict(bonus=dict(points=rounded(bonus_points, 2), max_points=10, eligible_rounds=eligible_rounds))
        cap = rounded(dimension_weight * dimension_count + Fraction(10 * through, 9), 2)
        evidence_cap = rounded(dimension_weight * unlocked + Fraction(10 * valid, 9), 2)
        raw_score = rounded(total + bonus_points, 2) if valid else None
        score = min(raw_score, evidence_cap, 100 if s_eligible else 94.99) if valid else None
    return dict(version=version, through=through, valid_pairs=valid, score=score, raw_score=raw_score, max_score=100,
                grade=grade_for(score) if valid else None, stage_cap=cap, stage_max_grade=grade_for(cap),
                evidence_cap=evidence_cap, s_eligible=s_eligible, dimensions=items, rounds=rounds, **bonus)
