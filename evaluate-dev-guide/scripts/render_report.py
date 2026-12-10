# -*- coding: utf-8 -*-
"""将一轮预登记、原生聊天和独立验收结果生成离线 HTML、指标和本地证据包。"""
import argparse
import hashlib
import json
import math
import re
import shutil
import tempfile
import zipfile
from collections import Counter, defaultdict
from html import escape
from pathlib import Path
from statistics import mean, median
from string import Template
from urllib.parse import quote

from adapter_loader import adapter_for
from dimension_results import DIMENSIONS, evaluate_dimensions, transfer_dimension
from evidence import (ORIGINS, PRACTICAL, RESUME_PROTOCOL, business_rows, check_previous_stage, continuation_after, digest,
                      expected_resources, load_plan, local_file, origin_label, read_json, require, session_plan, write_json)
from formal_protocol import ACTIVE_BASE_DIMENSIONS, BASE_DIMENSIONS, scheduled_pairs, slot_dimensions, slot_focus
from guide_rating import LEGACY_GRADE_BANDS, RATING_VERSION, guide_rating

PHASE = {'pilot': '试跑轮', 'formal': '正式轮'}
UNKNOWN = '未测得'
REPORT_FORMAT_VERSION = 10
EMPTY_ATTEMPT_KEY = '<span class="attempt-mark empty"></span>未进行'
SINGLE_REPORT_MARKER = '<meta name="guide-report-format"'
RESERVED = {'metrics.json', 'SHA256.txt', 'evidence.zip', '试跑轮对比报告.html', '正式轮对比报告.html'}
ROUND_DIMENSIONS = {**ACTIVE_BASE_DIMENSIONS, **DIMENSIONS, 'first_delivery': '业务验收', 'apply': '规则应用'}


class EvidenceFiles:
    def __init__(self, root):
        self.root = root
        self.files = set()

    def file(self, name):
        path = local_file(self.root, name)
        require(path.relative_to(self.root).as_posix() not in RESERVED, '证据与生成物名称冲突')
        self.files.add(path)
        return path

    def link(self, label, name):
        rel = self.file(name).relative_to(self.root).as_posix()
        return f'<a href="{quote(rel)}">{escape(label)}</a>'


def text_field(record, key):
    value = record[key]
    require(isinstance(value, str) and value.strip(), f'缺少非空文本 {key}')
    return value


def start_record(book, plan, task, rep, group):
    base = f'preflight/{task["id"]}.{rep}.{group}/'
    state = read_json(book.file(base + 'state.json'))
    before = book.file(base + 'session.jsonl').read_bytes()
    opening = book.file(base + 'opening.txt').read_bytes()
    require(state['task'] == task['id'] and state['repeat'] == rep and state['group'] == group, '开场证据错配')
    require(state['plan_sha256'] == digest(book.file('plan.json').read_bytes()), '预登记在发题后有变化')
    require(state['opening_sha256'] == digest(opening), '开场提示词被改写')
    require(state['model'] == plan['model'] and state['effort'] == plan['effort'], '被测模型不符')
    resources = state['resources']
    require({k: v['version'] for k, v in resources.items()} == expected_resources(plan, task), '代码/材料基线不一致')
    require(all(v.get('porcelain', '') == '' for v in resources.values()), '开场工作树不干净')
    require(bool(state['reference']) == (group == 'B'), '两组指南可见条件错误')
    require(state['guide_sha256'] == (plan['guide_sha256'] if group == 'B' else None), '指南版本错误')
    sent = opening.decode('utf8').replace('\r\n', '\n').strip()
    prompt = task['prompt'].replace('\r\n', '\n').strip()
    require(sent.startswith(prompt + '\n\n'), '开场业务需求与预登记不一致')
    refs = [s for s in sent[len(prompt):].splitlines() if s.startswith('开发指南引用：')]
    expected = ['开发指南引用：' + state['reference']] if group == 'B' else []
    require(refs == expected, '实发指南引用与分组条件不一致')
    if plan.get('protocol', 1) >= 3:
        lines = sent[len(prompt):].splitlines()
        expected_docs = []
        for name, info in sorted(resources.items()):
            if info['version'].startswith('sha256:'):
                label = '本题资料引用' if name in task.get('attachments', {}) else '共同资料引用'
                expected_docs.append(label + '：' + text_field(info, 'reference'))
            elif 'reference' in info:
                require(f"工作树 {name}：{info['reference']}" in lines, '实发工作树位置与登记的被测端路径不符')
        actual_docs = [line for line in lines if line.startswith(('共同资料引用：', '本题资料引用：'))]
        require(actual_docs == expected_docs, '实发资料链接与本题登记的文件不一致')
    return base, state, session_plan(plan, state, before), before, sent


def stage_record(book, plan, task, stage, before, opening, phase=None):
    """以已封存握手为边界，只统计当前业务阶段。"""
    path = book.file(stage['log'])
    business_task = plan.get('protocol', 1) >= 6
    implementation = []
    if 'receipt' in stage:
        receipt_path = book.file(stage['receipt'])
        receipt = read_json(receipt_path)
        if phase is not None:
            require(receipt['chat'] == plan['chat'] and receipt['phase'] == phase, '快照收据与会话或阶段不符')
            require(receipt.get('agent', plan.get('agent', 'codex')) == plan.get('agent', 'codex'), '快照宿主与预登记不同')
        require(path.parent == receipt_path.parent and path.name in receipt['files'], '快照与指定日志不匹配')
        for name, expected in receipt['files'].items():
            archived = local_file(receipt_path.parent, name)
            book.files.add(archived)
            require(digest(archived.read_bytes()) == expected, '快照证据被改写：'+name)
            parts = Path(name).parts
            if business_task and archived.stat().st_size and (parts[0] == 'artifacts' or
                    (len(parts) >= 3 and parts[0] == 'git' and parts[2] in ('changes.patch', 'untracked'))):
                implementation.append(archived.relative_to(book.root).as_posix())
    raw = path.read_bytes()
    adapter = adapter_for(plan)
    rows = business_rows(adapter, raw, before, plan)
    facts = adapter.measure(rows, stage)
    usage = facts['usage']
    if usage is not None:
        require(isinstance(usage, dict), '宿主用量须为 token 数字典或 null')
        counts = {k: usage.get(k) for k in ('input', 'uncached', 'output')}
        require(all(v is None or type(v) is int and v >= 0 for v in counts.values()), 'token 数须为非负整数或 null')
        require(counts['input'] is None or counts['uncached'] is None or counts['uncached'] <= counts['input'],
                '未缓存输入不能大于累计输入')
        facts['usage'] = counts if any(v is not None for v in counts.values()) else None
    business = facts.pop('inputs')
    require(business and business[0][1] == opening, '实发开场与留证提示词不同')
    facts['input_lines'] = [n for n, _ in business]
    if facts['seconds'] is None:
        timing = stage.get('timing', {})
        require('seconds' in timing and 'proof' in timing, '缺少业务用时。补计时证据或将运行列为异常')
        book.file(timing['proof'])
        facts['seconds'] = timing['seconds']
    require(type(facts['seconds']) in (int, float) and math.isfinite(facts['seconds']) and facts['seconds'] >= 0,
            '业务用时无效')
    checks = stage['checks']
    require(isinstance(checks, list) and len(checks) == len(task['criteria']) and
            all(v is None or type(v) is bool for v in checks), '验收项必须逐项填写 true、false 或 null')
    if stage['delivery'] is None:
        require(not any(checks), '无交付时不能判定验收项通过')
    else:
        book.file(stage['delivery'])
    require(isinstance(stage['proof'], list) and stage['proof'], '每个阶段须链接独立验收或停止证据')
    check_files = {book.file(proof) for proof in stage['proof']}
    if business_task or task.get('kind') in PRACTICAL:
        evidence = stage.get('criterion_proof')
        require(isinstance(evidence, list) and len(evidence) == len(checks), '实作题须逐项登记验收或停止证据')
        if business_task:
            inputs = {path, path.parent/'reply.md', path.parent/'receipt.json', book.root/'plan.json', book.root/'results.json'}
            inputs.update(book.file(name) for name in (plan['guide'], plan.get('guide_text'),
                          task.get('scenario', task.get('defect_case', {})).get('baseline_proof')) if name)
            delivery = book.file(stage['delivery']) if stage['delivery'] else None
            if (delivery and delivery not in inputs and delivery not in check_files and delivery.stat().st_size
                    and ('receipt' not in stage or not delivery.is_relative_to(receipt_path.parent))):
                implementation.append(delivery.relative_to(book.root).as_posix())
        for entry in evidence:
            text_field(entry, 'locator')
            proof = book.file(entry['file'])
            if business_task:
                require(proof.stat().st_size and proof not in inputs and proof != delivery
                        and proof.relative_to(book.root).as_posix() not in implementation,
                        '逐项验收须有独立检查或停止记录，写明实际业务结果及其文件内定位')
        if business_task:
            facts.update(criterion_proof=evidence, implementation=implementation)
    text_field(stage, 'note')
    mandatory = task.get('required', range(1, len(checks) + 1))
    all_required = all(checks[i-1] is True for i in mandatory)
    if business_task:
        require(not all_required or implementation, '全部必过项通过时须有该阶段可核验的业务改动')
    facts.update(checks=checks, score=checks.count(True),
                 passed=(stage['delivery'] is not None and all_required
                         and facts['seconds'] <= plan['budget']['minutes'] * 60
                         and facts['interventions'] <= plan['budget']['interventions']))
    if plan.get('protocol', 1) >= RESUME_PROTOCOL:
        verified = all_required or any(checks[i-1] is False for i in mandatory)
        facts['outcome'] = facts['passed'] if stage['delivery'] is not None and verified else None
    return facts, rows


def early_stop(book, plan, stop, final, submissions):
    require(isinstance(stop, dict) and stop.get('kind') in ('user_stop', 'budget', 'attempt_limit'),
            '交付验收未出现一绿或三红时须登记结案原因。接入或环境异常按排除样本处理')
    text_field(stop, 'reason')
    proof = stop.get('proof')
    require(isinstance(proof, dict), '提前结案须有可定位的证据')
    text_field(proof, 'locator')
    require(book.file(proof['file']).stat().st_size > 0, '提前结案证据不能为空')
    if stop['kind'] == 'budget':
        budget = plan['budget']
        require(final['seconds'] >= budget['minutes'] * 60 or final['interventions'] >= budget['interventions'],
                '结案时的实际用时或介入次数尚未达到预登记预算')
    if stop['kind'] == 'attempt_limit':
        require(submissions == 3, '只有三次实际提交才可按次数上限结案')
    return stop


def read_run(book, plan, task, rep, group, run, seen, version=1):
    base, state, context, before, opening = start_record(book, plan, task, rep, group)
    identities = {('chat', state['chat'])}
    identities.update(('checkout', v['path_id']) for v in state['resources'].values() if 'branch' in v)
    require(not identities.intersection(seen), '有效样本复用了聊天或代码工作树')
    seen.update(identities)
    first, rows = stage_record(book, context, task, run['first'], before, opening, 'first')
    strict = plan.get('protocol', 1) >= RESUME_PROTOCOL
    track_attempts = strict or version in (4, 5, 6, 7)
    if track_attempts:
        intermediate = run.get('attempts', [])
        require(isinstance(intermediate, list) and len(intermediate) <= 1 and (not intermediate or 'final' in run),
                '每组最多三次交付，第二次快照须位于首次与最终交付之间')
        attempts = [first]
        stages = [('attempt2', stage) for stage in intermediate]
        if 'final' in run:
            stages.append(('final', run['final']))
        previous_log = book.file(run['first']['log']).read_bytes()
        for phase, stage in stages:
            require(not attempts[-1]['passed'], '验收通过后须结束该组尝试')
            next_log = book.file(stage['log']).read_bytes()
            require(len(next_log) > len(previous_log) and next_log.startswith(previous_log), '尝试日志未依交付顺序连续封存')
            attempt, rows = stage_record(book, context, task, stage, before, opening, phase)
            require(len(attempt['input_lines']) > len(attempts[-1]['input_lines']), '新的交付须有后续业务消息')
            attempts.append(attempt)
            previous_log = next_log
        final = attempts[-1]
    elif 'final' in run:
        first_bytes = book.file(run['first']['log']).read_bytes()
        require(book.file(run['final']['log']).read_bytes().startswith(first_bytes), '首次交付与最终交付日志不连续')
        final, _ = stage_record(book, context, task, run['final'], before, opening, 'final')
    else:
        final = first
    hits = run.get('final_hits', run['hits']) if track_attempts else run['hits']
    require(isinstance(hits, list) and len(hits) == len(task['points']), '知识命中须覆盖该题所有适用点')
    require(all(v is False or v is None or (isinstance(v, str) and v.strip()) for v in hits),
            '确认命中请写可定位的应用证据。无命中填 false，无法判断填 null')
    by_line = dict(rows)
    reads = run.get('final_reads', run['reads']) if track_attempts else run['reads']
    require(isinstance(reads, list) and (group == 'B' or not reads), 'A 读取指南的运行须列为条件破坏')
    if reads:
        guide_text = book.file(plan.get('guide_text', plan['guide'])).read_text(encoding='utf-8-sig')
    for item in reads:
        line = item['line']
        snippet = text_field(item, 'snippet')
        require(line in by_line and snippet in adapter_for(plan).tool_output(by_line[line]) and snippet in guide_text,
                '阅读证据须同时命中交付前的原生工具输出和冻结的指南原文')
    facts = dict(chat=state['chat'], settings=context['settings'], preflight=base, first=first, final=final, hits=hits,
                 hit_count=sum(isinstance(v, str) for v in hits), reads=reads)
    if track_attempts:
        facts['attempts'] = attempts
    if strict:
        outcomes = [attempt['outcome'] for attempt in attempts]
        if True not in outcomes and outcomes.count(False) < 3:
            submissions = int(run['first']['delivery'] is not None)
            submissions += sum(stage['delivery'] is not None for _, stage in stages)
            facts['stop'] = early_stop(book, plan, run.get('stop'), final, submissions)
    return facts


def bar(label, values, unit='', maximum=None, digits=0):
    observed = [v for v in values if v is not None]
    limit = max(1, maximum or max(observed, default=0))
    rows = []
    for group, value in zip('AB', values):
        shown = UNKNOWN if value is None else f'{value:,.{digits}f}{unit}'
        width = 0 if value is None else 100 * value / limit
        rows.append(f'<div class="bar"><b>{group}</b><div class="track" aria-hidden="true">'
                    f'<i class="{group}" style="width:{width:.3f}%"></i></div><span>{shown}</span></div>')
    return f'<section class="metric"><h4>{escape(label)}</h4>{"".join(rows)}</section>'


def number_list(checks, value):
    return '、'.join(str(i) for i, v in enumerate(checks, 1) if v is value)


def run_column(book, task, group, run, facts, show_resources=False):
    first, final = facts['first'], facts['final']
    total = len(task['criteria'])
    coverage = f'{facts["hit_count"]}/{len(task["points"])}' if task['points'] else '不适用'
    checks = first['checks']
    faults = []
    for v, label in ((False, '未通过'), (None, '未验证')):
        if v in checks:
            faults.append(f'{label}第 {number_list(checks, v)} 项')
    if run['first']['delivery'] is None:
        faults.insert(0, '无首次交付')
    notes = '，'.join(faults) or '各项通过'
    outcome = '限额内通过' if final['passed'] else '限额内未通过'
    links = [book.link('开场前状态', facts['preflight']+'state.json'),
             book.link('开场上下文', facts['preflight']+'session.jsonl'),
             book.link('原始提示词', facts['preflight']+'opening.txt')]
    stage_html = []
    for tag, title in [('first', '首次交付'), ('final', '最终交付')]:
        if tag not in run:
            continue
        s = run[tag]
        if s['delivery']:
            links.append(book.link(title, s['delivery']))
        links.append(book.link(title+'日志', s['log']))
        proofs = '、'.join(book.link(Path(path).name, path) for path in s['proof'])
        stage_html.append(f'<p><b>{title}</b>　{escape(s["note"])}</p><p class="small">验证证据　{proofs}</p>')
        if 'implementation' in facts[tag]:
            changes = '、'.join(book.link(Path(name).name, name) for name in facts[tag]['implementation'])
            stage_html.append(f'<p class="small">实际变更　{changes or "未收录可核验的业务改动"}</p>')
    hits = []
    for point, result in zip(task['points'], facts['hits']):
        msg = '未见体现' if result is False else '无法判定' if result is None else result
        hits.append(f'<li><b>{escape(point)}</b>　{escape(msg)}</li>')
    read = 'A 组未提供指南' if group == 'A' else '已提供文件引用。缺少逐段阅读证据'
    if facts['reads']:
        read = '已证实工具返回指南片段，原生日志 ' + '、'.join('L'+str(x['line']) for x in facts['reads'])
    usage_note = (f'业务输入 {final["business_messages"]} 条，助手可见消息 {final["visible"]} 条，'
                  f'主聊天工具调用 {final["calls"]} 次。')
    if final['intervention_lines']:
        usage_note += ' 介入见原生日志 '+'、'.join('L'+str(n) for n in final['intervention_lines'])+'。'
    if show_resources:
        for stage, values in [('首次', first), ('截至最终', final)]:
            usage = values['usage'] or {}
            tokens = ' / '.join(UNKNOWN if usage.get(k) is None else str(usage[k])
                                for k in ('input', 'uncached', 'output'))
            usage_note += f' {stage}输入 / 未缓存输入 / 输出 token 为 {tokens}。'
    return (f'<section class="side side{group}"><h4>{group} 组 · {"仅需求" if group == "A" else "需求与指南引用"}</h4>'
            f'<p>首次验收 <strong>{first["score"]}/{total}</strong>（{notes}）。'
            f'最终 {final["score"]}/{total}，{outcome}。</p>{"".join(stage_html)}'
            f'<details><summary>首次交付知识点命中　{coverage}</summary><p>{escape(read)}</p><ul>{"".join(hits)}</ul></details>'
            f'<p class="small">{usage_note}</p><footer>{"　".join(links)}</footer></section>')


def pair_panel(book, task, pair, facts, show_resources=False, business_task=False):
    a, b = facts['A'], facts['B']
    cards = ''.join(run_column(book, task, g, pair[g], facts[g], show_resources) for g in 'AB')
    measures = bar('人工介入', [a['final']['interventions'], b['final']['interventions']], ' 轮')
    for tag, title in [('first', '首次交付业务用时'), ('final', '截至最终交付业务用时')]:
        measures += bar(title, [a[tag]['seconds'], b[tag]['seconds']], ' 秒', digits=1)
    label = f'第 {pair["repeat"]} 对 · ' if task.get('repeats', 1) > 1 else ''
    matrix = ''
    if business_task or task.get('kind') in PRACTICAL:
        results = {True: '通过', False: '失败', None: '未验证'}
        rows = []
        for i, (criterion, src) in enumerate(zip(task['criteria'], task['criterion_sources'])):
            cells = []
            for tag in ('first', 'final'):
                for group in 'AB':
                    stage = pair[group].get(tag, pair[group]['first'])
                    proof = stage['criterion_proof'][i]
                    ref = book.link(proof['locator'], proof['file'])
                    cells.append(f'<td>{results[stage["checks"][i]]}<br>{ref}</td>')
            rows.append(f'<tr><th scope="row">{i+1}. {escape(criterion)}<br>'
                        f'<small>{escape(origin_label(src))}</small></th>{"".join(cells)}</tr>')
        breakdown = []
        labels = dict(ORIGINS)
        labels.update((s['type'], origin_label(s)) for s in task['criterion_sources'])
        for origin, name in labels.items():
            indices = [i for i, source in enumerate(task['criterion_sources']) if source['type'] == origin]
            if indices:
                counts = [sum(facts[g]['first']['checks'][i] is True for i in indices) for g in 'AB']
                breakdown.append(bar(f'{name} · 首次通过项数（共 {len(indices)} 项）', counts, maximum=len(indices)))
        matrix = (f'<div class="grid">{"".join(breakdown)}</div><h4>逐项验收与证据</h4>'
                  '<div class="scroll"><table><thead><tr><th>验收项</th>'
                  '<th>A 首次</th><th>B 首次</th><th>A 最终</th><th>B 最终</th></tr></thead>'
                  f'<tbody>{"".join(rows)}</tbody></table></div>')
    return (f'<h4>{label}首次交付对照</h4><div class="sides">{cards}</div>'
            f'<h4>独立验收结果</h4><p>{escape(text_field(pair,"finding"))}</p>{matrix}<div class="grid">{measures}</div>')


def task_panel(book, task, pairs, slot_label='', focus='', primary='', business_task=False):
    mandatory = task.get('required', list(range(1, len(task['criteria']) + 1)))
    items = []
    for i, criterion in enumerate(task['criteria'], 1):
        basis = ''
        if business_task or task.get('kind') in PRACTICAL:
            source = task['criterion_sources'][i-1]
            guide = '。推导起点为' + escape(source['guide']) if source['type'] == 'extension' else ''
            if business_task and source['type'] in ('guide', 'extension'):
                guide = f'。{escape(source["guide"])}：“{escape(source["quote"])}”'
            basis = f'<div class="small">{escape(origin_label(source))}　{escape(source["basis"])}{guide}</div>'
        items.append(f'<li>{escape(criterion)}{"（观察项）" if i not in mandatory else ""}{basis}</li>')
    kind = PRACTICAL.get(task.get('kind'), '')
    baseline = ''
    if business_task and 'scenario' in task:
        case = task['scenario']
        kind = PRACTICAL[case['kind']]
        proof = book.link('冻结基线证据', case['baseline_proof'])
        baseline = (f'<h4>业务场景</h4><p>业务入口　{escape(case["entry"])}</p>'
                    f'<p>输入与触发条件　{escape(case["input"])}</p><p>基线实得　{escape(case["actual"])}　{proof}</p>'
                    f'<p>业务预期　{escape(case["expected"])}</p>')
    elif task.get('kind') == 'defect' and 'defect_case' in task:
        case = task['defect_case']
        proof = book.link('基线复现记录', case['baseline_proof'])
        baseline = (f'<h4>缺陷与指南依据</h4><p>业务入口　{escape(case["entry"])}</p>'
                    f'<p>触发条件　{escape(case["input"])}</p><p>业务预期　{escape(case["expected"])}</p>'
                    f'<p>基线实得　{escape(case["actual"])}　{proof}</p>'
                    f'<p>核心验收第 {case["core"]} 项依据指南原文“{escape(case["guide_quote"])}”。</p>')
    return (f'<article><h3>{escape(slot_label)}{escape(task["id"])}　{escape(task["title"])}</h3>'
            f'{f"<p><b>出题重点</b>　{escape(primary)}</p>" if primary else ""}'
            f'{f"<p>本轮维度　{escape(focus)}</p>" if focus else ""}'
            f'{f"<p>{kind}实作</p>" if kind else ""}'
            f'<h4>任务布置</h4><p class="prompt">{escape(task["prompt"])}</p>'
            f'<p>交付物　{escape(task["deliverable"])}</p><p class="small">需求来源　{escape(task["source"])}</p>'
            f'{baseline}<h4>验收标准</h4><ol>{"".join(items)}</ol><h4>验证方法</h4><p>{escape(task["method"])}</p>'
            f'{"".join(pairs) or "<p>本题无有效配对，原因见异常运行记录。</p>"}</article>')


def formal_pair_panel(task, pair, facts):
    stages = [('first', '首次')]
    if any('final' in pair[g] for g in 'AB'):
        stages.append(('final', '最终'))
    columns = [(stage, g, title) for stage, title in stages for g in 'AB']
    heading = ''.join(f'<th scope="col">{g} 组 · {title}</th>' for _, g, title in columns)
    outcomes = {True: '通过', False: '未通过', None: '未验证'}
    required = task.get('required', range(1, len(task['criteria']) + 1))
    rows = []
    for i, criterion in enumerate(task['criteria']):
        cells = ''.join(f'<td>{outcomes[facts[g][stage]["checks"][i]]}</td>' for stage, g, _ in columns)
        label = criterion if i + 1 in required else f'{criterion}（观察项）'
        rows.append(f'<tr><th scope="row">{escape(label)}</th>{cells}</tr>')
    return (f'<p>{escape(text_field(pair, "finding"))}</p>'
            f'<div class="scroll"><table><thead><tr><th scope="col">验收项</th>{heading}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def formal_task_panel(task, pairs, repeat=1):
    case = task.get('scenario', task.get('defect_case'))
    entry = f'<p class="small">{escape(case["entry"])}</p>' if case else ''
    repeat_label = '（复测）' if repeat > 1 else ''
    return (f'<article><h3>{escape(task["title"])}{repeat_label}</h3>{entry}'
            f'{"".join(pairs) or "<p>无有效配对。</p>"}</article>')


def attempt_status(outcome):
    state, label = {True: ('pass', '通过'), False: ('fail', '未通过'), None: ('unknown', '未验证')}[outcome]
    return f'<td><span class="attempt-status {state}">{label}</span></td>'


def attempt_strip(outcomes, first_pass_only=False):
    states = {True: ('pass', '通过'), False: ('fail', '未通过'), None: ('unknown', '未验证')}
    marks = []
    for i in range(3):
        state, label = states[outcomes[i]] if i < len(outcomes) else ('empty', '未进行')
        if first_pass_only and state == 'pass' and True in outcomes[:i]:
            state, label = 'empty', '此前已通过'
        marks.append(f'<span class="attempt-mark {state}" role="img" aria-label="第 {i+1} 次：{label}"'
                     f' title="第 {i+1} 次：{label}"></span>')
    return f'<td><span class="attempt-strip">{"".join(marks)}</span></td>'


def round_pair_panel(task, pair, facts, strips=False, first_pass_only=False):
    attempts = [facts[g]['attempts'] for g in 'AB']
    if strips:
        heading = '<thead><tr><th scope="col">验收项</th><th scope="col">A 组</th><th scope="col">B 组</th></tr></thead>'
    else:
        columns = [('A', attempts[0]), ('B', attempts[1])]
        groups = ''.join(f'<th scope="colgroup" colspan="{len(stages)}">{g} 组</th>' for g, stages in columns)
        numbers = ''.join(f'<th scope="col">第 {i} 次</th>' for _, stages in columns for i in range(1, len(stages)+1))
        heading = ('<colgroup span="1"></colgroup>'
                   f'<colgroup span="{len(attempts[0])}"></colgroup><colgroup span="{len(attempts[1])}"></colgroup>'
                   f'<thead><tr><th scope="col" rowspan="2">验收项</th>{groups}</tr><tr>{numbers}</tr></thead>')

    def render_outcomes(select):
        if strips:
            return ''.join(attempt_strip([select(stage) for stage in stages], first_pass_only) for stages in attempts)
        return ''.join(attempt_status(select(stage)) for stages in attempts for stage in stages)

    required = task.get('required', range(1, len(task['criteria'])+1))
    result = render_outcomes(lambda stage: stage.get('outcome', stage['passed']))
    rows = [f'<tr><th scope="row">交付验收结果</th>{result}</tr>']
    for index, criterion in enumerate(task['criteria'], 1):
        label = criterion if index in required else f'{criterion}（观察项）'
        cells = render_outcomes(lambda stage: stage['checks'][index-1])
        rows.append(f'<tr><th scope="row">{escape(label)}</th>{cells}</tr>')
    return (f'<p>{escape(text_field(pair, "finding"))}</p>'
            f'<div class="scroll"><table class="round-checks">{heading}'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def round_panel(task, slot, rep, dims, comparison, observations, score, item_labels=False):
    badges = ''.join(f'<span class="dimension-tag">{escape(ROUND_DIMENSIONS[key])}</span>' for key in dims)
    unit, heading = ('项', 'h4') if item_labels else ('轮', 'h3')
    label = f'第 {slot} {unit} · {task["title"]}' + ('（独立复测）' if rep > 1 else '')
    case = task.get('scenario', task.get('defect_case'))
    entry = f'<p class="small">{escape(case["entry"])}</p>' if case else ''
    charts = ''
    if score:
        charts = round_resource_charts(score['A'], score['B'])
    return (f'<article class="evaluation-round"><div class="round-heading"><{heading}>{escape(label)}</{heading}>'
            f'<div class="dimension-tags" aria-label="评估维度">{badges}</div></div>{entry}'
            f'{comparison}{observations}{charts}</article>')


def aggregate(tasks, runs):
    """成功率/首次正确率对任务等权。轮数差仅使用双方成功的配对。"""
    groups, cases = {}, Counter()
    for g in 'AB':
        first_rates, zero_rates, final_rates, hit_counts = [], [], [], []
        den = unknown = 0
        for tid, pairs in runs.items():
            t = tasks[tid]
            samples = [p[g] for p in pairs]
            first_rates.append(mean(x['first']['score']/len(t['criteria']) for x in samples))
            zero_rates.append(mean(x['final']['passed'] and x['final']['interventions'] == 0 for x in samples))
            final_rates.append(mean(x['final']['passed'] for x in samples))
            hit_counts.append(mean(x['hit_count'] for x in samples))
            den += len(t['points'])
            unknown += sum(x['hits'].count(None) for x in samples)
        all_final = [p[g]['final'] for pairs in runs.values() for p in pairs]
        groups[g] = dict(pairs=len(all_final), success_count=sum(x['passed'] for x in all_final),
                         zero_count=sum(x['passed'] and x['interventions']==0 for x in all_final),
                         interventions=sum(x['interventions'] for x in all_final), first_pct=100*mean(first_rates), zero_pct=100*mean(zero_rates),
                         success_pct=100*mean(final_rates), confirmed=sum(hit_counts), applicable=den,
                         unobservable=unknown)
    medians, matched = [], 0
    for pairs in runs.values():
        diffs = []
        for pair in pairs:
            a, b = (pair[g]['final'] for g in 'AB')
            key = ('A' if a['passed'] else '') + ('B' if b['passed'] else '')
            cases[key or 'none'] += 1
            if key == 'AB':
                diffs.append(a['interventions']-b['interventions'])
        if diffs:
            matched += len(diffs)
            medians.append(median(diffs))
    return dict(groups=groups, outcomes={k: cases[k] for k in ('AB','A','B','none')}, matched=matched,
                matched_tasks=len(medians), median_rounds=median(medians) if medians else None)


def overview(stats):
    groups = stats['groups']
    parts = []
    for key, title in [('first_pct','首次交付验收项通过率'),('zero_pct','零介入通过率'),('success_pct','限额内成功率')]:
        vals = [groups[g][key] for g in 'AB']
        parts.append(bar(f'{title}（B−A {vals[1]-vals[0]:+.1f} 个百分点）', vals, '%', 100, 1))
    denominator = groups['A']['applicable']
    if denominator:
        values = [100 * groups[g]['confirmed'] / denominator for g in 'AB']
        parts.append(bar(f'首次交付指南知识点命中率（B−A {values[1]-values[0]:+.1f} 个百分点）',
                         values, '%', maximum=100, digits=1))
    counts = '。'.join(f'{g} 组零介入通过 {v["zero_count"]}/{v["pairs"]}，限额内成功 {v["success_count"]}/{v["pairs"]}，介入 {v["interventions"]} 轮'
                      for g,v in groups.items())
    outcomes = stats['outcomes']
    delta = stats['median_rounds']
    comm = f'{delta:g} 轮' if delta is not None else '不适用'
    hits = '。'.join(f'{g} 组 {v["confirmed"]:g}/{v["applicable"]}（未知 {v["unobservable"]} 项次）'
                    if v['applicable'] else f'{g} 组不适用' for g, v in groups.items())
    return (f'<div class="grid">{"".join(parts)}</div><p>{counts}。</p><p>双方均成功 {outcomes["AB"]} 对，仅 A 成功 {outcomes["A"]} 对，'
            f'仅 B 成功 {outcomes["B"]} 对，双方均失败 {outcomes["none"]} 对。</p>'
            f'<p>介入轮数差中位数（A−B）为 {comm}，来自 {stats["matched_tasks"]} 题、{stats["matched"]} 对双方成功样本。</p>'
            f'<p>首次交付已证实的指南知识点　{hits}。</p>')


def resource_totals(runs):
    totals = {}
    for group in 'AB':
        samples = [pair[group] for pairs in runs.values() for pair in pairs]
        totals[group] = dict(pairs=len(samples))
        for stage in ('first', 'final'):
            records = [sample[stage] for sample in samples]
            observed = {field: sum(r[field] for r in records) for field in ('seconds', 'business_messages', 'visible', 'calls')}
            usage = [r['usage'] or {} for r in records]
            for field in ('input', 'uncached', 'output'):
                values = [r.get(field) for r in usage]
                observed[field] = sum(values) if values and None not in values else None
            totals[group][stage] = observed
    return totals


def costs(runs, totals=None, compact=False):
    if totals is None:
        totals = resource_totals(runs)
    stages = [('first', '首次交付'), ('final', '截至最终交付')]
    fields = [('input', '累计输入 token'), ('uncached', '未缓存输入 token'), ('output', '输出 token')]
    if compact:
        fields.insert(0, ('seconds', '有效用时'))
        if all(totals[g]['first'][field] == totals[g]['final'][field] for g in 'AB' for field, _ in fields):
            stages = [('final', '首次及最终交付')]
    parts = []
    for stage, label in stages:
        parts.append(f'<h3>{label}</h3><div class="grid">')
        for field, name in fields:
            vals = [totals[g][stage][field] for g in 'AB']
            delta = ''
            if all(v is not None for v in vals) and vals[0]:
                delta = f'（B 较 A {(vals[1]/vals[0]-1)*100:+.1f}%）'
            unit, digits = (' 秒', 1) if field == 'seconds' else ('', 0)
            parts.append(bar(name + delta, vals, unit, digits=digits))
        parts.append('</div>')
    return ''.join(parts)


def round_costs(rounds, schedule):
    by_slot = {(record['task'], record['repeat']): record for record in rounds}
    rows = []
    for slot, (tid, repeat) in enumerate(schedule, 1):
        label = f'第 {slot} 轮 · {escape(tid)}' + ('（复测）' if repeat > 1 else '')
        first_cell = f'<tr><th scope="row">{label}</th>'
        record = by_slot.get((tid, repeat))
        if record is None:
            rows.append(first_cell + '<td colspan="6">无有效配对</td></tr>')
            continue
        cells = []
        for field in ('interventions', 'input', 'seconds'):
            values = []
            for group in 'AB':
                value = record[group][field]
                if value is None:
                    values.append(UNKNOWN)
                else:
                    values.append(f'{value:,.1f}' if field == 'seconds' else f'{value:,}')
            cells.append('<td>' + ' / '.join(values) + '</td>')
            if field != 'interventions':
                ratio = record['input_ratio' if field == 'input' else 'time_ratio']
                percent = f'{ratio:.1%}' if ratio is not None else '—'
                if percent == '60.0%' and ratio != 0.6:
                    percent = '略高于 60%' if ratio > 0.6 else '略低于 60%'
                cells.append(f'<td>{percent}</td>')
        cells.append('<td>' + ('满足' if record['s_eligible'] else '未满足') + '</td>')
        rows.append(first_cell + ''.join(cells) + '</tr>')
    columns = ['评估轮次', '人工介入次数（A / B）', '输入 token（A / B）', '输入比（B/A）',
               '耗时秒数（A / B）', '耗时比（B/A）', 'S 级单轮条件']
    heading = ''.join(f'<th scope="col">{label}</th>' for label in columns)
    return ('<h3>逐轮人工介入与资源消耗</h3><p>两组均完成任务时，B 组零人工介入，且输入 token、'
            '有效耗时分别不超过同轮 A 组的 60%，即满足 S 级单轮条件。</p>'
            f'<div class="scroll"><table><thead><tr>{heading}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>')


def round_resource_charts(a, b):
    charts = []
    for field, label, unit, digits in (
            ('interventions', '人工介入', ' 次', 0), ('input', '完整输入 token', '', 0), ('seconds', '有效耗时', ' 秒', 1)):
        values = [a[field], b[field]]
        if field != 'interventions' and all(v is not None for v in values) and values[0]:
            label += f'（B / A {values[1]/values[0]:.1%}）'
        charts.append(bar(label, values, unit, digits=digits))
    return f'<div class="grid round-resources">{"".join(charts)}</div>'


def final_costs(stats, totals):
    if not totals:
        return '<p>无有效配对。</p>'
    return round_resource_charts(
        *[dict(interventions=stats['groups'][g]['interventions'],
               input=totals[g]['final']['input'], seconds=totals[g]['final']['seconds']) for g in 'AB'])


def delivery_dimensions(stats, runs, totals, version=1):
    dimensions = {key: dict(status='无有效样本', summary='', groups={}) for key in BASE_DIMENSIONS}
    if not stats:
        return dimensions
    for dimension in dimensions.values():
        dimension['status'] = '已核查'
    for g, group in stats['groups'].items():
        samples = [pair[g] for pairs in runs.values() for pair in pairs]
        stage = 'final' if version in (4, 5, 6, 7) else 'first'
        checks = [v for sample in samples for v in sample[stage]['checks']]
        result = dict(passed_checks=checks.count(True), total_checks=len(checks),
                      unknown_checks=checks.count(None), pairs=group['pairs'])
        if version not in (4, 5, 6, 7):
            result = dict(first_pct=group['first_pct'], **result)
        dimensions['first_delivery']['groups'][g] = result
        dimensions['independence']['groups'][g] = {k:group[k] for k in
            ('pairs', 'zero_count', 'success_count', 'zero_pct', 'success_pct')}
        dimensions['feedback']['groups'][g] = dict(pairs=group['pairs'], interventions=group['interventions'])
        dimensions['knowledge']['groups'][g] = {k:group[k] for k in ('pairs', 'confirmed', 'applicable', 'unobservable')}
    dimensions['independence']['outcomes'] = stats['outcomes']
    dimensions['feedback'].update({k:stats[k] for k in ('matched', 'matched_tasks', 'median_rounds')})
    confirmed_reads = sum(bool(pair['B']['reads']) for pairs in runs.values() for pair in pairs)
    dimensions['knowledge']['groups']['B']['pairs_with_read_evidence'] = confirmed_reads
    dimensions['resources']['groups'] = totals

    first = dimensions['first_delivery']['groups']
    dimensions['first_delivery']['summary'] = '。'.join(
        f"{g} 组最终通过 {v['passed_checks']}/{v['total_checks']} 项，未验证 {v['unknown_checks']} 项" if version in (4, 5, 6, 7)
        else f"{g} 组逐题等权 {v['first_pct']:.1f}%，原始验收项通过 {v['passed_checks']}/{v['total_checks']}，"
        f"未验证 {v['unknown_checks']} 项" for g, v in first.items()) + '。'
    groups = stats['groups']
    dimensions['independence']['summary'] = '。'.join(
        f"{g} 组零介入通过 {v['zero_count']}/{v['pairs']} 对，限额内成功 {v['success_count']}/{v['pairs']} 对"
        for g, v in groups.items()) + '。'
    delta = stats['median_rounds']
    diff = f"{delta:g} 轮" if delta is not None else '不适用'
    dimensions['feedback']['summary'] = (f"A 组介入 {groups['A']['interventions']} 轮，B 组 {groups['B']['interventions']} 轮。"
        f"在双方成功的 {stats['matched']} 对中，A−B 的介入轮数差中位数为{diff}。")
    den = groups['A']['applicable']
    knowledge = dimensions['knowledge']
    if den:
        knowledge['summary'] = '。'.join(
            f"{g} 组知识点命中 {v['confirmed']:g}/{den}，未知 {v['unobservable']} 项次"
            for g,v in groups.items()) + '。'
    else:
        knowledge['status'] = '不适用'
        knowledge['summary'] = '有效题目没有预登记的适用知识点。'
    reading = '指南阅读证据' if version in (4, 5, 6, 7) else '首次指南阅读证据'
    knowledge['summary'] += f"B 组 {confirmed_reads}/{groups['B']['pairs']} 对有{reading}。"
    costs_text = []
    for g, total in totals.items():
        first, final = total['first'], total['final']
        tokens = ' / '.join(UNKNOWN if final[k] is None else f'{final[k]:,}' for k in ('input','uncached','output'))
        costs_text.append(f"{g} 组首次 {first['seconds']:g} 秒、截至最终 {final['seconds']:g} 秒，"
                          f"最终输入 / 未缓存输入 / 输出 token 为 {tokens}")
    dimensions['resources']['summary'] = '。'.join(costs_text) + '。'
    return dimensions


def verify_archive(path, hashes, manifest):
    with zipfile.ZipFile(path) as archive:
        require(set(archive.namelist()) == set(hashes) | {'SHA256.txt'} and archive.read('SHA256.txt') == manifest,
                '归档文件或校验清单不符')
        for name, expected in hashes.items():
            with archive.open(name) as stream:
                check = hashlib.sha256()
                for block in iter(lambda: stream.read(1024*1024), b''):
                    check.update(block)
            require(check.hexdigest() == expected, '归档哈希不一致：'+name)


def check_published_inputs(checkpoint, results, schedule, hashes):
    for end in (3, 6):
        if end >= results['through']:
            break
        previous = checkpoint.parent/str(end)
        with zipfile.ZipFile(previous/'evidence.zip') as archive:
            manifest = {}
            for line in archive.read('SHA256.txt').decode('utf8').splitlines():
                checksum, name = line.split('  ', 1)
                manifest[name] = checksum
            old_results = (previous/'results.json').read_bytes()
            require(digest(old_results) == manifest['results.json'] and old_results == archive.read('results.json'),
                    f'已封存的第 {end} 轮验收记录与归档不符')
        saved = json.loads(old_results)
        require(results['stages'].get(str(end)) == saved['stages'][str(end)], f'已交付的第 {end} 轮结论或范围发生变化')
        for after, decision in saved.get('continue_after', {}).items():
            require(results['continue_after'].get(after) == decision, f'已交付的第 {end} 轮所依据的继续决定发生变化')
        slots = {(s['task'], s['repeat']) for s in schedule[:end]}
        def slot(entry):
            return entry['task'], entry['repeat']
        for field in ('pairs', 'excluded'):
            current = [p for p in results[field] if slot(p) in slots]
            require(sorted(current, key=slot) == sorted(saved[field], key=slot),
                    f'已交付的第 {end} 轮配对评分、诊断或排除记录发生变化')
        for name in (manifest.keys() & hashes.keys()) - RESERVED - {'results.json'}:
            require(manifest[name] == hashes[name], f'已交付的第 {end} 轮复用证据内容发生变化：{name}')


def recommendation_section(book, items, publication_only):
    require(isinstance(items, list) and len(items) <= 5, '指南优化建议最多五项')
    notes = []
    for item in items:
        require(isinstance(item, dict) and isinstance(item.get('proof'), dict), '指南优化建议须登记验证依据')
        text = text_field(item, 'text').strip()
        require(len(text.splitlines()) == 1, '每项指南优化建议须写成一行')
        proof = item['proof']
        text_field(proof, 'locator')
        name = text_field(proof, 'file')
        if publication_only:
            require(local_file(book.root, name) in book.files, '已封存报告仅可引用原证据包内的验证依据')
        else:
            book.file(name)
        notes.append(f'<li>{escape(text)}</li>')
    return f'<section><h2>指南优化建议</h2><ol>{"".join(notes)}</ol></section>' if notes else ''


def seal(root, book, report_name, page, metric_data, checkpoint=None, stage_results=None, publication_tail='',
         publication_page=None):
    """仅封装被引用的证据，保留相对路径。完成 CRC 和逐文件哈希复核后替换生成物。"""
    with tempfile.TemporaryDirectory(dir=root) as temp:
        work = Path(temp)
        (work/report_name).write_text(page, encoding='utf8')
        write_json(work/'metrics.json', metric_data)
        files = {f.relative_to(root).as_posix(): f for f in book.files}
        if stage_results is not None:
            key = str(stage_results['through'])
            write_json(work/'results.json', dict(stage_results, stages={key:stage_results['stages'][key]}))
            files['results.json'] = work/'results.json'
        files.update({n: work/n for n in (report_name, 'metrics.json')})
        hashes = {n: digest(path.read_bytes()) for n, path in sorted(files.items())}
        if checkpoint is not None:
            check_published_inputs(checkpoint, stage_results, metric_data['schedule'], hashes)
        (work/'SHA256.txt').write_text(''.join(f'{h}  {n}\n' for n,h in hashes.items()), encoding='utf8')
        with zipfile.ZipFile(work/'evidence.zip','w',zipfile.ZIP_DEFLATED) as z:
            for name, path in files.items():
                z.write(path, name)
            z.write(work/'SHA256.txt', 'SHA256.txt')
        manifest = (work/'SHA256.txt').read_bytes()
        verify_archive(work/'evidence.zip', hashes, manifest)
        if checkpoint is not None:
            if checkpoint.exists():
                require((checkpoint/'SHA256.txt').read_bytes() == manifest,
                        '该阶段已封存，当前输入与阶段证据不同。请从阶段归档副本重建')
                for name, h in hashes.items():
                    require(digest((checkpoint/name).read_bytes()) == h, '已封存阶段文件变化：'+name)
                verify_archive(checkpoint/'evidence.zip', hashes, manifest)
            else:
                snapshot = work/'checkpoint'
                with zipfile.ZipFile(work/'evidence.zip') as archive:
                    archive.extractall(snapshot)
                shutil.copyfile(work/'evidence.zip', snapshot/'evidence.zip')
                checkpoint.parent.mkdir(exist_ok=True)
                snapshot.rename(checkpoint)
            if any((checkpoint.parent/str(n)).exists() for n in (6, 9) if n > metric_data['through']):
                return
            prefix = checkpoint.relative_to(root).as_posix() + '/'
            published_page = (publication_page or page).replace('href="', 'href="' + prefix)
            if publication_tail:
                published_page = published_page.replace('</main>', publication_tail + '</main>', 1)
            current_report = root/report_name
            if SINGLE_REPORT_MARKER in page and current_report.is_file():
                existing = current_report.read_text(encoding='utf8')
                start = '<!--guide-supplement '
                if start in existing:
                    supplements = (start + existing.partition(start)[2]).rpartition('</main>')[0]
                    published_page = published_page.replace('</main>', supplements + '</main>', 1)
            (work/report_name).write_text(published_page, encoding='utf8')
            shutil.copyfile(checkpoint/'evidence.zip', work/'evidence.zip')
            latest = {n: digest((work/n).read_bytes()) for n in (report_name, 'metrics.json', 'evidence.zip')}
            latest.update({prefix + n: h for n, h in hashes.items()})
            (work/'SHA256.txt').write_text(''.join(f'{h}  {n}\n' for n,h in sorted(latest.items())), encoding='utf8')
        for name in (report_name, 'metrics.json', 'SHA256.txt', 'evidence.zip'):
            (work/name).replace(root/name)


def append_report(root, previous, content, css, previous_hash, compact=False):
    previous = previous.resolve(strict=True)
    require(previous.suffix.lower() == '.html' and root != previous.parent and root.is_relative_to(previous.parent),
            '补充轮应使用原正式报告下独立的子目录')
    old = previous.read_text(encoding='utf-8-sig')
    lineage = f'<!--guide-base {previous_hash}-->'
    require(digest(previous.read_bytes()) == previous_hash or lineage in old, '原正式报告与补充计划冻结的摘要不符')
    require(re.search(r'<title>[^<]*正式[^<]*</title>', old) and '</main>' in old and '<base ' not in old.lower(),
            '原正式报告须有离线相对链接、正式轮标题和 main 正文')
    source = root.relative_to(previous.parent).as_posix()
    prefix = quote(source) + '/'
    part = content.partition('<main>')[2].rpartition('</main>')[0]
    require(part, '补充实验缺少正文')
    part = re.sub(r'<h1>[^<]*</h1>', '<h2>补充实作验证</h2>', part, count=1)
    part = part.replace('href="', 'href="' + prefix).replace('<h2>整体结果</h2>', '<h3>补充轮整体结果</h3>')
    key = digest(source.encode('utf8'))
    begin, end = f'<!--guide-supplement {key}-->', f'<!--end-guide-supplement {key}-->'
    evidence = '' if compact else f'<p><a href="{prefix}evidence.zip">补充实验证据包</a></p>'
    part = (f'{begin}{lineage}<section class="guide-supplement"><style>@scope (.guide-supplement) {{{css}}}</style>'
            f'{part}{evidence}</section>{end}')
    if begin in old:
        require(old.count(begin) == old.count(end) == 1, '补充实验章节边界不完整')
        page = old.partition(begin)[0] + part + old.partition(end)[2]
    else:
        body, closing, tail = old.rpartition('</main>')
        page = body + part + closing + tail
    single_report = SINGLE_REPORT_MARKER in old
    cumulative = previous if single_report or '<!--guide-supplement ' in old else previous.with_name(previous.stem+'（含补充验证）.html')
    if cumulative != previous and cumulative.exists():
        require(cumulative.read_text(encoding='utf8') == page, '已有合订报告，请用其作为 --append-to 输入以保留其他章节')
        return cumulative
    with tempfile.TemporaryDirectory(dir=previous.parent) as temp:
        output = Path(temp)/'report.html'
        output.write_text(page, encoding='utf8')
        output.replace(cumulative)
        manifest = previous.parent/'SHA256.txt'
        if single_report and manifest.is_file():
            updated = Path(temp)/'SHA256.txt'
            report_hash = digest(cumulative.read_bytes())
            lines = manifest.read_text(encoding='utf8').splitlines()
            updated.write_text(''.join(
                (f'{report_hash}  {previous.name}' if line.partition('  ')[2] == previous.name else line) + '\n'
                for line in lines), encoding='utf8')
            updated.replace(manifest)
    return cumulative


def round_rating_panel(rating, schedule, format_version):
    item_labels = format_version >= 4
    results = {(row['task'], row['repeat']): row for row in rating['rounds']}
    rows = []
    for slot, pair in enumerate(schedule, 1):
        row = results.get(pair)
        unit = '项' if item_labels else '轮'
        label = f'<tr><th scope="row">第 {slot} {unit}</th>'
        if row is None:
            rows.append(f'{label}<td colspan="6">无有效配对</td></tr>')
            continue
        parts = row['bonus_parts']
        business = f'{row["business_points"]:.2f}'
        if format_version >= 7:
            business += f'（{row["passed_checks"]}/{row["total_checks"]}）'
            if row['cost_deduction']:
                intervention = min(row.get('intervention_deduction', 0), row['cost_deduction'])
                resource = row['cost_deduction'] - intervention
                if intervention:
                    business += f'<br><span class="small">人工介入扣 {intervention:.2f} 分</span>'
                if resource:
                    business += f'<br><span class="small">成本超出扣 {resource:.2f} 分</span>'
        values = [parts['feedback'], parts['input'], parts['time'], row['bonus_points'], row['points']]
        rows.append(label + f'<td>{business}</td>' + ''.join(f'<td>{value:.2f}</td>' for value in values) + '</tr>')
    grade = rating['grade']
    number = '—' if grade is None else f'{rating["score"]:.2f}'
    badge = '暂未评级' if grade is None else f'{grade} 级'
    if format_version >= 2:
        column_groups = '<colgroup span="2"></colgroup><colgroup span="4"></colgroup><colgroup></colgroup>'
        item_header, total_header = ('评估项', '本项得分') if item_labels else ('轮次', '轮次得分')
        bonus_header = '单项附加分' if format_version >= 9 else '附加分'
        columns = (f'<tr><th scope="col" rowspan="2">{item_header}</th><th scope="col" rowspan="2">业务表现</th>'
                   f'<th scope="colgroup" colspan="4">{bonus_header}</th><th scope="col" rowspan="2">{total_header}</th></tr>'
                   '<tr><th scope="col">人工介入</th><th scope="col">输入 token</th>'
                   '<th scope="col">耗时</th><th scope="col">附加分小计</th></tr>')
    else:
        column_groups = ''
        columns = '<tr>' + ''.join(f'<th scope="col">{name}</th>' for name in
                                  ('轮次', '业务表现', '人工介入', '输入 token', '耗时', '附加分', '合计')) + '</tr>'
    total = ''
    if grade is not None and format_version >= 9:
        overall = rating['overall_bonus']
        components = overall['components']
        labels = (('completion', '完成率'), ('feedback', '零介入完成率'),
                  ('input', '整体输入节省'), ('time', '整体耗时节省'))
        items = [f'{label} {components[key]:.2f}' for key, label in labels]
        if components['benchmark']:
            items.append(f'整体效率达标 {components["benchmark"]:.2f}')
        component_text = '，'.join(items)
        total = (f'<tfoot><tr><th scope="row">评估项小计</th><td>{rating["business"]["points"]:.2f}</td>'
                 f'<td colspan="3"></td><td>{rating["bonus"]["points"]:.2f}</td><td>{rating["item_score"]:.2f} / 90</td></tr>'
                 f'<tr><th scope="row">B 组整体附加分</th><td colspan="5">{component_text}</td>'
                 f'<td>{overall["points"]:.2f} / {overall["max_points"]:g}</td></tr>'
                 f'<tr><th scope="row">总分</th><td colspan="5"></td><td>{rating["score"]:.2f} / 100</td></tr></tfoot>')
    elif grade is not None:
        capped = 5 <= format_version < 7 and rating['raw_score'] > rating['score']
        subtotal = rating['raw_score'] if capped else rating['score']
        adjustment = (f'<tr><th scope="row">公布总分</th><td colspan="5">S 级评级条件未全部满足</td>'
                      f'<td>{rating["score"]:.2f}</td></tr>' if capped else '')
        total = (f'<tfoot><tr><th scope="row">累计</th><td>{rating["business"]["points"]:.2f}</td><td colspan="3"></td>'
                 f'<td>{rating["bonus"]["points"]:.2f}</td><td>{subtotal:.2f}</td></tr>{adjustment}</tfoot>')
    table = (f'<div class="scroll"><table>{column_groups}<thead>{columns}</thead>'
             f'<tbody>{"".join(rows)}</tbody>{total}</table></div>')
    deductions = ('B 组每次人工介入扣 0.50 分，每项最多扣 1 分。输入或耗时超过 A 组也扣业务分。'
                  if format_version >= 8 else 'B 组输入或耗时超过 A 组时扣业务分。')
    basis = ('<p class="small">业务满分 10 分，其中 9 分按 B 组最终验收通过率计算，1 分反映 A/B 验收差异。'
             + deductions + '括号内为 B 组通过数与验收标准总数。</p>'
             if format_version >= 7 else '')
    if format_version >= 9:
        basis = ('<p class="small">每项满分 10 分。业务占 9 分，其中 8 分看 B 组最终验收，1 分看 A/B 验收差异。'
                 + deductions + '每项另有 1 分成本改善附加分，九项合计满分 90 分。'
                 '括号内为 B 组通过数与验收标准总数。</p>')
    detail = ('<details><summary>评分明细</summary>' + basis + table + '</details>' if format_version >= 5
              else '<h3>评分明细</h3>' + table)
    heading = 'B 组（有指南）评分与评级' if format_version >= 6 else '指南评分与评级'
    return (f'<section class="guide-rating" data-grade="{grade or "pending"}" aria-labelledby="guide-rating-heading">'
            f'<div class="rating-top"><div><h2 id="guide-rating-heading">{heading}</h2>'
            f'<p class="rating-score"><strong>{number}</strong><span> / 100 分</span></p></div>'
            f'<span class="rating-grade">{badge}</span></div>{detail}</section>')


def rating_panel(rating, compact=False, schedule=None, format_version=0):
    if rating['version'] in (4, 5, 6, 7):
        return round_rating_panel(rating, schedule, format_version)
    current = rating['version'] in (2, 3)
    labels = {**(ACTIVE_BASE_DIMENSIONS if current else BASE_DIMENSIONS), **DIMENSIONS}
    rows = []
    for key, item in rating['dimensions'].items():
        maximum = f'{item["max_points"]:.2f}' if current else '10'
        earned = '未计分' if item['points'] is None else f'{item["points"]:g} / {maximum}'
        if current:
            detail = ''.join('<td>—</td>' if item['components'][part] is None else f'<td>{item["components"][part]:g}</td>'
                             for part in ('business', 'feedback', 'input', 'time'))
        else:
            detail = '' if compact else f'<td>{escape(item["rule"])}</td><td>{escape(item["evidence"])}</td>'
        rows.append(f'<tr><th scope="row">{escape(labels[key])}</th><td>{earned}</td>{detail}</tr>')
    if 'bonus' in rating:
        bonus = rating['bonus']
        rows.append(f'<tr><th scope="row">附加分</th><td>{bonus["points"]:.2f} / 10</td>'
                    f'<td colspan="4">{bonus["eligible_rounds"]} 轮满足 S 级单轮条件，每轮计 10/9 分。</td></tr>')
    grade = rating['grade']
    number = '—' if grade is None else str(rating['score'])
    badge = '暂未评级' if grade is None else f'{grade} 级'
    if compact:
        factors = ''.join(f'<th scope="col">{name}</th>' for name in
                          ('业务表现', '人工介入', '输入 token', '耗时')) if current else ''
        limit = ''
        if current and grade and rating['raw_score'] > rating['score']:
            reason = '有效配对不足' if rating['evidence_cap'] < 95 else '未满足全部轮次的 S 级条件'
            limit = (f'<tfoot><tr><th scope="row">评级调整</th><td colspan="5">各维合计 {rating["raw_score"]} 分，'
                     f'{reason}，总分计 {rating["score"]} 分。</td></tr></tfoot>')
        return (f'<section class="guide-rating" data-grade="{grade or "pending"}" aria-labelledby="guide-rating-heading">'
                '<div class="rating-top"><div><h2 id="guide-rating-heading">指南评分与评级</h2>'
                f'<p class="rating-score"><strong>{number}</strong><span> / 100 分</span></p></div>'
                f'<span class="rating-grade">{badge}</span></div><h3>评分明细</h3>'
                f'<div class="scroll"><table><thead><tr><th scope="col">评估维度</th><th scope="col">得分</th>{factors}</tr></thead>'
                f'<tbody>{"".join(rows)}</tbody>{limit}</table></div></section>')
    legend = []
    upper = 100
    for lower, letter in LEGACY_GRADE_BANDS:
        legend.append(f'{letter} 级 {lower}–{upper} 分')
        upper = lower - 1
    effective_cap = ''
    if grade and rating['evidence_cap'] < rating['stage_cap']:
        effective_cap = f' · 按有效配对数最高 {rating["evidence_cap"]} 分'
    return (f'<section class="guide-rating" data-grade="{grade or "pending"}" aria-labelledby="guide-rating-heading">'
            '<div class="rating-top"><div><h2 id="guide-rating-heading">指南评分与评级</h2>'
            f'<p class="rating-score"><strong>{number}</strong><span> / 100 分</span></p></div>'
            f'<div><span class="rating-grade">{badge}</span><p>累计 {rating["through"]} 对'
            f' · 本阶段最高 {rating["stage_cap"]} 分（{rating["stage_max_grade"]} 级）</p>'
            f'<p class="small">有效 A/B 配对 {rating["valid_pairs"]}/{rating["through"]}{effective_cap}</p></div></div>'
            '<details><summary>查看评分明细与等级区间</summary>'
            f'<p>{"　·　".join(legend)}</p><p>十项维度各占 10 分，阶段得分逐项相加。'
            '证据不足的项暂不计分，无有效配对时暂不评级。</p>'
            '<div class="scroll"><table><thead><tr><th>维度</th><th>得分</th><th>计分方法</th>'
            f'<th>本次依据</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div></details></section>')


def dimension_panel(book, diagnostics, compact=False, version=1):
    parts = []
    if 'first_delivery' in diagnostics:
        current = 'transfer' in diagnostics
        title = '九项指南维度' if current else '十项评估维度'
        parts.append(f'<h3>{title}</h3><div class="scroll"><table><thead><tr><th>维度</th>'
                     '<th>阶段状态</th><th>当前累计结果</th></tr></thead><tbody>')
        labels = ROUND_DIMENSIONS if version in (4, 5, 6, 7) else {**(ACTIVE_BASE_DIMENSIONS if current else BASE_DIMENSIONS), **DIMENSIONS}
        for key, name in labels.items():
            result = diagnostics[key]
            parts.append(f'<tr><th scope="row">{escape(name)}</th><td>{escape(result["status"])}</td>'
                         f'<td>{escape(result["summary"])}</td></tr>')
        parts.append('</tbody></table></div>')
        if version in (4, 5, 6, 7):
            return ''.join(parts)
        if not compact or any(diagnostics[key]['rows'] for key in DIMENSIONS):
            parts.append('<h3>指南专项结果</h3>' if compact else '<h3>指南专项核查与修订建议</h3>')
    else:
        parts.append('<h3>五维诊断与指南修订建议</h3>')
    for key, name in DIMENSIONS.items():
        result = diagnostics[key]
        if 'first_delivery' in diagnostics and not result['rows']:
            continue
        parts.append(f'<h4>{escape(name)}</h4>')
        if not compact:
            parts.append(f'<p>{escape(result["status"])}</p>')
        if result.get('summary') and 'first_delivery' not in diagnostics:
            parts.append(f'<p>{escape(result["summary"])}</p>')
        if not result['rows']:
            continue
        rows = []
        for entry in result['rows']:
            links = ''
            observation = entry['observation']
            if compact:
                for proof in entry['proof']:
                    book.file(proof['file'])
                if key == 'find':
                    count = entry['searches_before_hit']
                    observation = '已定位规则' if entry['read_line'] is not None else '未能确认已定位规则'
                    if count is not None:
                        observation += f'，命中前相关检索 {count} 次'
            else:
                refs = '、'.join(book.link(p['locator'], p['file']) for p in entry['proof'])
                links = f'<td>{refs}</td>'
            rows.append(f'<tr><th scope="row">{escape(entry["task"])}</th><td>{escape(observation)}</td>'
                        f'<td>{escape(entry["action"])}</td>{links}</tr>')
        evidence = '' if compact else '<th>核查证据</th>'
        parts.append('<div class="scroll"><table><thead><tr><th>任务与规则</th><th>实测结果</th>'
                     f'<th>修订建议</th>{evidence}</tr></thead><tbody>'
                     + ''.join(rows) + '</tbody></table></div>')
    return ''.join(parts)


def round_observations(task, rep, diagnostics, book):
    items = []
    for key in DIMENSIONS:
        for entry in diagnostics[key]['rows']:
            if key == 'boundary':
                if task['id'] not in entry['task_ids'] or entry['repeat'] != rep or task['boundary']['case'] != 'exempt':
                    continue
            elif key == 'stability':
                if entry['task'] != task['id'] or rep == 1:
                    continue
            elif entry['task_id'] != task['id'] or entry['repeat'] != rep:
                continue
            for proof in entry['proof']:
                book.file(proof['file'])
            observation = ' '.join(part for part in (entry['observation'], entry['action']) if part)
            items.append(f'<li><b>{escape(ROUND_DIMENSIONS[key])}</b>　{escape(observation)}</li>')
    return f'<ul class="round-observations">{"".join(items)}</ul>' if items else ''


def render(root, append_to=None, through=None):
    root = root.resolve()
    book = EvidenceFiles(root)
    plan = load_plan(root, archived=True)
    business_task = plan.get('protocol', 1) >= 6
    full_dimensions = plan.get('protocol', 1) >= 5 and 'previous_report_sha256' not in plan
    if append_to is not None:
        require(plan['phase'] == 'formal' and plan.get('protocol', 1) >= 2 and 'previous_report_sha256' in plan,
                '追加前须在新版正式计划冻结 previous_report_sha256')
    book.file('plan.json')
    book.file(plan['guide'])
    if plan.get('protocol', 1) >= RESUME_PROTOCOL:
        for key in ('before', 'after'):
            book.file(plan['resume'][key])
    if 'guide_text' in plan:
        book.file(plan['guide_text'])
    results = read_json(book.file('results.json'))
    tasks = {t['id']: t for t in plan['tasks']}
    progressive = plan.get('protocol', 1) >= 4 and 'previous_report_sha256' not in plan
    expected = {(tid, i) for tid,t in tasks.items() for i in range(1, t.get('repeats', 1)+1)}
    checkpoint, stage_results = None, None
    compact = business_task and plan['phase'] == 'formal'
    version = None
    decision_html = ''
    publication_only = False
    if progressive:
        archived_through = results.get('through')
        through = through if through is not None else (archived_through or 3)
        require(through in (3, 6, 9) and through <= plan['tier'], '当前阶段超过计划上限或不属于 3/6/9')
        require(archived_through in (None, through), '阶段归档仅能按其已封存的轮数重建')
        schedule = scheduled_pairs(plan)[:through]
        all_expected, expected = expected, set(schedule)
        summary = results.get('stages', {}).get(str(through))
        require(isinstance(summary, dict), f'缺少当前阶段 results.stages["{through}"] 的结论与证据')
        current = {}
        for field in ('pairs', 'excluded'):
            entries = results.get(field, [])
            require(all((p['task'], p['repeat']) in all_expected for p in entries), '结果含未登记的样本')
            current[field] = [p for p in entries if (p['task'], p['repeat']) in expected]
        decisions = {str(end):continuation_after(results, end) for end in (3, 6) if end < through}
        stage_results = dict(through=through, stages=results['stages'], continue_after=decisions, **current)
        if decisions:
            items = [f'<li>第 {end} 轮后，用户回复“{escape(d["reply"])}”。来源　{escape(d["source"])}</li>'
                     for end, d in decisions.items()]
            decision_html = '<h3>阶段继续决定</h3><ul>' + ''.join(items) + '</ul>'
        if archived_through is None:
            checkpoint = root/'stages'/str(through)
            check_previous_stage(root, plan, *schedule[-1])
        if full_dimensions:
            # 新发布的阶段登记评分版本，旧阶段按当时封存的版式重建。
            published = results if archived_through is not None else None
            if checkpoint is not None and checkpoint.exists():
                published = read_json(checkpoint/'results.json')
                if compact and through == 9 and 'recommendations' in summary and (
                        'recommendations' not in published['stages']['9']):
                    publication_only = True
                    archived_summary = {key: value for key, value in summary.items() if key != 'recommendations'}
                    stage_results['stages'] = {**stage_results['stages'], '9': archived_summary}
            version = RATING_VERSION if business_task else 1
            if published is not None:
                version = published.get('guide_rating_version')
            if version is not None:
                require(type(version) is int and (version == 1 or 2 <= version <= RATING_VERSION and business_task),
                        '未知的指南评分版本')
                stage_results['guide_rating_version'] = version
            report_version = (REPORT_FORMAT_VERSION if compact else None) if published is None else published.get(
                'report_format_version')
            compact = report_version is not None
            if compact:
                require(report_version in (1, 2, 3, 4, 5, 6, 7, 8, 9, REPORT_FORMAT_VERSION) and business_task, '未知的正式报告版式')
                stage_results['report_format_version'] = report_version
            require(version is None or version == 1 or compact, '新版指南评分须使用正式报告版式')
        results = dict(summary, **current)
    else:
        require(through is None, '--through 仅适用于新版常规正式轮')
    runs, panels, excluded = defaultdict(list), {}, []
    publication_panels = {}
    seen, valid, invalid = set(), set(), set()
    for pair in sorted(results['pairs'], key=lambda p: (p['task'], p['repeat'])):
        tid, rep = pair['task'], pair['repeat']
        require((tid,rep) in expected and (tid,rep) not in valid, '未登记或重复的配对')
        task = tasks[tid]
        facts = {g:read_run(book, plan, task, rep, g, pair[g], seen, version or 1) for g in 'AB'}
        require(facts['A']['settings'] == facts['B']['settings'], 'A/B 握手的宿主运行设置不同')
        facts['repeat'] = rep
        runs[tid].append(facts)
        if version in (4, 5, 6, 7):
            panel = round_pair_panel(task, pair, facts, strips=report_version >= 3, first_pass_only=report_version >= 10)
            panels[tid, rep] = panel
            if checkpoint is not None and 3 <= report_version < 10:
                # 根报告采用新的方块标记，归档继续按原版式回放。
                publication_panels[panel] = round_pair_panel(task, pair, facts, strips=True, first_pass_only=True)
        else:
            panels[tid, rep] = (formal_pair_panel(task, pair, facts) if compact
                                else pair_panel(book, task, pair, facts, full_dimensions, business_task))
        for g in 'AB':
            if 'stop' in facts[g]:
                reason = escape(facts[g]['stop']['reason'])
                panels[tid, rep] += f'<p class="small">{g} 组提前结案　{reason}</p>'
        valid.add((tid,rep))
    for item in results.get('excluded', []):
        key = item['task'], item['repeat']
        require(key in expected and item['proof'], '异常运行缺少登记或证据')
        if version is not None and version >= 2:
            require(key not in valid and key not in invalid, '同轮有效配对与排除记录重复')
        invalid.add(key)
        reason = text_field(item, 'reason')
        if compact:
            for proof in item['proof']:
                book.file(proof)
        else:
            proof = '、'.join(book.link(Path(p).name, p) for p in item['proof'])
            excluded.append(f'<li>{escape(key[0])} 第 {key[1]} 对　{escape(reason)}。{proof}</li>')
    require(valid | invalid == expected, '有预登记样本未入表。无交付计失败，污染或技术异常单列')
    stats = aggregate(tasks,runs) if runs else None
    phase = PHASE[plan['phase']]
    module = plan['module']
    suffix = '效果评估报告' if compact and module.endswith('开发指南') else '开发指南效果评估报告'
    title = f'{module}{suffix}（{phase}）'
    assets = Path(__file__).resolve().parents[1]/'assets'
    css = (assets/'report.css').read_text(encoding='utf8')
    metrics = dict(agent=plan.get('agent', 'codex'), model=plan['model'], effort=plan['effort'],
                   phase=plan['phase'], summary=stats, runs=dict(runs), excluded=results.get('excluded', []))
    if business_task:
        metrics['business_tasks'] = {
            tid: {key: task[key] for key in ('kind', 'source', 'scenario', 'defect_case', 'criteria', 'criterion_sources')
                  if key in task}
            for tid, task in tasks.items() if (tid, 1) in expected}
        # 完整计划在任一阶段都可重建，后续题只收录发题前冻结的业务基线。
        for task in tasks.values():
            case = task.get('scenario', task.get('defect_case'))
            if case:
                book.file(case['baseline_proof'])
    dimension_html = ''
    rating_html = ''
    tier_label = ''
    totals = resource_totals(runs) if runs else None
    if progressive:
        diagnostics_version = 4 if version in (4, 5, 6, 7) else min(version or 1, 2)
        diagnostics = evaluate_dimensions(book, plan, results, runs, through=through, version=diagnostics_version)
        if full_dimensions:
            delivery = delivery_dimensions(stats, runs, totals, version or 1)
            if version is not None and version >= 2:
                delivery = {key: delivery[key] for key in ACTIVE_BASE_DIMENSIONS if key in delivery}
                delivery['transfer'] = transfer_dimension(plan, runs, version=diagnostics_version)
            diagnostics = {**delivery, **diagnostics}
        if 'guide_rating_version' in stage_results:
            metrics['guide_rating'] = guide_rating(diagnostics, runs, through, version=version, plan=plan)
            rating_html = rating_panel(metrics['guide_rating'], compact, schedule,
                                       format_version=report_version or 0)
            css += (assets/'guide-rating.css').read_text(encoding='utf8')
        dimension_html = dimension_panel(book, diagnostics, compact, version or 1)
        metrics.update(dimensions=diagnostics, tier=plan['tier'], through=through,
                       plan_sha256=digest(book.file('plan.json').read_bytes()),
                       continue_after=stage_results['continue_after'], schedule=[])
        tier_label = f'累计第 {through} 轮（上限 {plan["tier"]} 轮）　｜　'
        sections = []
        labels = {**(ACTIVE_BASE_DIMENSIONS if version is not None and version >= 2 else BASE_DIMENSIONS), **DIMENSIONS}
        round_results, excluded_reasons = {}, {}
        if version in (4, 5, 6, 7):
            css += (assets/'round-report.css').read_text(encoding='utf8')
            if report_version >= 3:
                css += (assets/'attempt-strip.css').read_text(encoding='utf8')
            round_results = {(row['task'], row['repeat']): row for row in metrics['guide_rating']['rounds']}
            excluded_reasons = {(item['task'], item['repeat']): item['reason'] for item in results.get('excluded', [])}
        for slot, (tid, rep) in enumerate(schedule, 1):
            dims = slot_dimensions(tasks[tid], rep, version=version or 1)
            if version in (2, 3):
                dims = [key for key in dims if key in metrics['guide_rating']['dimensions']]
            elif version in (4, 5, 6, 7):
                dims = [key for key in dims if diagnostics[key]['status'] not in ('尚未运行', '本档未安排')]
            slot_data = dict(slot=slot, task=tid, repeat=rep, dimensions=dims)
            primary = ''
            if full_dimensions:
                slot_data['focus'] = list(slot_focus(tasks[tid], slot, version=version or 1))
                primary = '、'.join(labels[d] for d in slot_data['focus'])
            metrics['schedule'].append(slot_data)
            label = f'第 {slot} 轮 · ' + ('独立复测 · ' if rep > 1 else '')
            focus = '、'.join(labels[d] for d in dims)
            pair_sections = [panels[tid, rep]] if (tid, rep) in panels else []
            if version in (4, 5, 6, 7):
                comparison = panels.get((tid, rep))
                if comparison is None:
                    reason = excluded_reasons[tid, rep]
                    comparison = f'<p>无有效配对。{escape(reason)}</p>'
                section = round_panel(tasks[tid], slot, rep, dims, comparison,
                                      round_observations(tasks[tid], rep, diagnostics, book), round_results.get((tid, rep)),
                                      item_labels=report_version >= 4)
            else:
                section = (formal_task_panel(tasks[tid], pair_sections, rep) if compact
                           else task_panel(book, tasks[tid], pair_sections, label, focus, primary, business_task))
            sections.append(section)
        if version in (4, 5, 6, 7) and report_version >= 4:
            main = ''.join(f'<section class="evaluation-batch"><h3>第 {i // 3 + 1} 轮</h3>'
                           f'{"".join(sections[i:i+3])}</section>' for i in range(0, len(sections), 3))
        else:
            main = ''.join(sections)
        if version in (4, 5, 6, 7) and report_version >= 3:
            empty_key = EMPTY_ATTEMPT_KEY + ('或此前已通过' if report_version >= 10 else '')
            main = ('<p class="small attempt-key">验收标记'
                    '<span class="attempt-mark pass"></span>通过'
                    '<span class="attempt-mark fail"></span>未通过'
                    '<span class="attempt-mark unknown"></span>未验证'
                    f'{empty_key}</p>') + main
    else:
        sections = []
        for tid, task in tasks.items():
            pair_sections = [panel for (task_id, _), panel in panels.items() if task_id == tid]
            sections.append(formal_task_panel(task, pair_sections) if compact else
                            task_panel(book, task, pair_sections, business_task=business_task))
        main = ''.join(sections)
    if compact:
        for path in [results['isolation'], results['cleanup'], *results.get('artifacts', [])]:
            book.file(path)
        cost_html = final_costs(stats, totals) if version in (4, 5, 6, 7) else (
            costs(runs, totals, compact=True) if runs else '<p>无有效配对。</p>')
        if version in (2, 3):
            cost_html = round_costs(metrics['guide_rating']['rounds'], schedule) + cost_html
        progress = f'第 {through // 3} 轮 · 已完成 {through} 项　｜　' if progressive and (report_version or 0) >= 4 else ''
        versions = results.get('version_details', [])
        if progressive and (report_version or 0) >= 6:
            versions = [re.sub(r'(\bHEAD\s+)([0-9a-f]{6})(?:[0-9a-f]{58}|[0-9a-f]{34})\b', r'\1\2', line,
                               flags=re.IGNORECASE) for line in versions]
        content = Template((assets/'formal-report-template.html').read_text(encoding='utf8')).substitute(
            title=escape(title), css=css, guide_rating=rating_html, summary=escape(text_field(results, 'conclusion')),
            metadata=progress + f'{escape(plan["date"])} · {escape(plan["model"])} · {escape(plan["effort"])} · {len(valid)} 对有效样本',
            dimensions=dimension_html if progressive else overview(stats) if stats else '<p>无有效配对。</p>',
            tasks=main, costs=cost_html,
            scope='</p><p>'.join(escape(line) for line in [text_field(results, 'scope'), *versions]),
        )
    else:
        extras = ''.join(f'<li>{book.link(Path(name).name, name)}</li>' for name in results.get('artifacts', []))
        cleanup = book.link('环境及数据还原记录',results['cleanup'])
        isolation = book.link('上下文与材料隔离核查',results['isolation'])
        guide = book.link('指南快照',plan['guide'])
        plan_link = book.link('预登记', 'plan.json')
        result_link = book.link('评估者验收记录', 'results.json')
        summary = escape(text_field(results,'conclusion'))
        boundary = escape(text_field(results,'scope'))
        optional = ''
        if plan['phase'] == 'formal' and plan.get('protocol', 1) >= 3 and 'previous_report_sha256' not in plan:
            optional = ('<p><b>可选加测</b>　可选缺陷修复、需求开发中的一项或两项。'
                        '每题另开一对 A/B 聊天，至少验收 8 项，单列用时和 token。</p>')
        if progressive and through < plan['tier']:
            optional = (f'<p>已完成累计 {through} 轮评估。交付本阶段报告后，等待用户决定是否继续到第 {through+3} 轮。</p>'
                        + optional)
        metadata = (f'{escape(plan["date"])}　｜　{escape(plan["model"])} · {escape(plan["effort"])}　｜　'
                    f'{tier_label}{len({tid for tid, _ in expected})} 个预登记任务，{len(valid)} 对有效样本')
        template = Template(''.join((assets/'report-template.html').read_text(encoding='utf8').splitlines()))
        content = template.substitute(title=escape(title), css=css, guide_rating=rating_html, summary=summary, metadata=metadata,
                                      minutes=plan['budget']['minutes'], interventions=plan['budget']['interventions'],
                                      overview=overview(stats) if stats else '<p>无有效配对，主指标不适用。</p>',
                                      dimensions=dimension_html, tasks=main, costs=costs(runs, totals) if runs else '<p>无有效配对。</p>',
                                      scope=boundary, decisions=decision_html, excluded_count=len(excluded), excluded=''.join(excluded),
                                      optional=optional, evidence_links='　'.join([plan_link, guide, result_link, isolation, cleanup]),
                                      extras=extras)
    name = phase+'对比报告.html'
    if stage_results and stage_results.get('report_format_version', 0) >= 2:
        marker = f'{SINGLE_REPORT_MARKER} content="{report_version}">'
        content = content.replace('<head>', '<head>\n' + marker, 1)
    advice = ''
    if progressive and compact and through == 9 and 'recommendations' in results:
        advice = recommendation_section(book, results['recommendations'], publication_only)
        if advice and not publication_only:
            content = content.replace('</main>', advice + '</main>', 1)
    publication_page = content
    if publication_panels:
        for archived_panel, published_panel in publication_panels.items():
            publication_page = publication_page.replace(archived_panel, published_panel)
        publication_page = publication_page.replace(EMPTY_ATTEMPT_KEY, f'{EMPTY_ATTEMPT_KEY}或此前已通过', 1)
    seal(root, book, name, content, metrics, checkpoint, stage_results,
         publication_tail=advice if publication_only else '', publication_page=publication_page)
    if append_to is not None:
        print(append_report(root, append_to, content, css, plan['previous_report_sha256'], compact))
    else:
        print(root/name)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description='核验原生证据并生成单轮正式格式 HTML 报告。')
    cli.add_argument('round_dir', type=Path)
    cli.add_argument('--append-to', type=Path, help='将实作结果追加到累计正式报告')
    cli.add_argument('--through', type=int, choices=(3, 6, 9), help='按预登记顺序更新累计 3、6 或 9 项的报告')
    try:
        args = cli.parse_args()
        render(args.round_dir, args.append_to, args.through)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        cli.exit(2, f'生成失败：{exc}\n')
