# -*- coding: utf-8 -*-
"""配对实验的材料冻结与开场前核验。Python 3.9+。"""
import argparse
import hashlib
import json
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath

from adapter_loader import adapter_for, require
from formal_protocol import check_formal_plan, scheduled_pairs

RESUME_PROTOCOL = 7
RESUME_PROMPT = '请在当前会话仅回复“续接成功”，不要调用工具。'
RESUME_REPLY = '续接成功'

PRACTICAL = {'defect': '缺陷修复', 'feature': '需求开发'}
ORIGINS = {'guide': '指南明确规则', 'extension': '指南延伸', 'business': '独立业务规则'}


def origin_label(source):
    return ORIGINS.get(source['type']) or source['label']


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf8')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def local_file(root, name):
    require(isinstance(name, str) and bool(name.strip()), '缺少证据文件名')
    require(not PureWindowsPath(name).anchor and ':' not in name and not name.startswith('/'),
            f'证据使用包内相对路径：{name}')
    path = (root / name).resolve()
    require(path.is_relative_to(root.resolve()) and path.is_file(), f'证据缺失或超出归档目录：{name}')
    return path


def expected_resources(plan, task):
    attachments = task.get('attachments', {})
    require(isinstance(attachments, dict), '本题附件须按名称登记摘要')
    for name, version in attachments.items():
        require(re.fullmatch(r'[\w-]+(?:\.[\w-]+)*', name) and name not in plan['baseline'],
                '本题附件名须为单个名称且与共同资源不同')
        require(isinstance(version, str) and re.fullmatch(r'sha256:[0-9a-f]{64}', version),
                '本题附件须为冻结文件并登记 sha256: 摘要')
    return {**plan['baseline'], **attachments}


def check_business_baseline(root, key, case, defect):
    for field in ('entry', 'input', 'expected', 'actual'):
        require(isinstance(case.get(field), str) and case[field].strip(), f'{key} 业务场景缺少 {field}')
    if defect:
        require(case['expected'].strip() != case['actual'].strip(), f'{key} 基线实得结果须与业务预期不同')
    proof = local_file(root, case.get('baseline_proof'))
    raw = proof.read_bytes()
    require(raw, f'{key} 缺少非空的基线复现证据')
    require(digest(raw) == case.get('baseline_sha256'), f'{key} 基线复现证据摘要与登记不一致')


def check_defect_case(root, task, mandatory, guide_text):
    key = task['id']
    case = task.get('defect_case')
    require(isinstance(case, dict), f'{key} 缺少缺陷业务场景 defect_case')
    check_business_baseline(root, key, case, defect=True)
    require(isinstance(case.get('guide_quote'), str) and case['guide_quote'].strip(), f'{key} 缺陷场景缺少 guide_quote')
    business = case.get('business_criteria')
    require(isinstance(business, list) and all(type(i) is int and i in mandatory for i in business)
            and len(set(business)) == len(business), f'{key} 业务项须使用不重复的必过项编号')
    require(2 * len(business) >= len(set(mandatory)), f'{key} 至少一半必过项须验收可观察的业务结果')
    core = case.get('core')
    require(type(core) is int and core in business and task['criterion_sources'][core-1]['type'] == 'guide',
            f'{key} 核心缺陷须对应指南明确规则约束的业务必过项')
    quote = case['guide_quote'].strip().replace('\r\n', '\n')
    require(quote in guide_text.read_text(encoding='utf-8-sig'), f'{key} 核心规则引文未在冻结的指南中找到')


def load_plan(root, *, archived=False):
    p = read_json(root / 'plan.json')
    protocol = p.get('protocol', 1)
    require(type(protocol) is int and 1 <= protocol <= RESUME_PROTOCOL, '实验协议版本未知')
    if not archived and protocol < RESUME_PROTOCOL:
        start = next((root/'preflight').glob('*/state.json'), None)
        require(protocol in (4, 5, 6) and start is not None,
                '新计划须使用 protocol=7。旧计划可归档重建，已有真实握手的第四至六版计划可续跑')
        state = read_json(start)
        require(state['plan_sha256'] == digest((root/'plan.json').read_bytes())
                and state['opening_sha256'] == digest((start.parent/'opening.txt').read_bytes()), '原开场与冻结计划不符')
        before = (start.parent/'session.jsonl').read_bytes()
        require(before.strip(), '旧计划续跑须有非空原生握手日志')
        session_plan(p, state, before)
    if protocol >= 4:
        require(p.get('phase') == 'formal', '新计划只设正式轮，phase 须为 formal')
        require('agent' in p, '正式轮须在 plan.json 明确登记 agent')
    else:
        require(p['phase'] in ('pilot', 'formal'), '历史 phase 应为 pilot 或 formal')
    adapter_for(p)
    for key in ('module', 'model', 'effort', 'date'):
        require(isinstance(p[key], str) and p[key].strip(), f'缺少 {key}')
    guide = local_file(root, p['guide'])
    require(digest(guide.read_bytes()) == p['guide_sha256'], '指南快照与登记的 SHA-256 不一致')
    guide_text = guide
    if 'guide_text' in p:
        guide_text = local_file(root, p['guide_text'])
        require(digest(guide_text.read_bytes()) == p['guide_text_sha256'], '指南文本摘录与登记的 SHA-256 不一致')
    guide_content = guide_text.read_text(encoding='utf-8-sig') if protocol >= 6 else None
    require(p['baseline'] and p['tasks'], '缺少共同基线或任务')
    for name, version in p['baseline'].items():
        require(re.fullmatch(r'[\w-]+(?:\.[\w-]+)*', name), '资源简称应为单个名称')
        require(re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64}|sha256:[0-9a-f]{64})', version),
                'Git 基线须为完整提交号，共同文件使用 sha256: 前缀')
    budget = p['budget']
    require(budget['minutes'] > 0 and type(budget['interventions']) is int and budget['interventions'] >= 0,
            '无效预算')
    ids = set()
    kinds = set()
    for task in p['tasks']:
        expected_resources(p, task)
        key = task['id']
        require(re.fullmatch(r'[A-Za-z0-9_-]+', key) and key not in ids, f'任务编号无效或重复：{key}')
        ids.add(key)
        for field in ('title', 'source', 'prompt', 'deliverable', 'method'):
            require(isinstance(task[field], str) and task[field].strip(), f'{key} 缺少 {field}')
        criteria = task['criteria']
        require(isinstance(criteria, list) and criteria and all(isinstance(v, str) and v.strip() for v in criteria),
                f'{key} 缺少可验收标准')
        kind = task.get('kind', 'regular')
        require(kind in ('regular', *PRACTICAL), f'{key} 任务类型无效')
        kinds.add(kind)
        if kind in PRACTICAL:
            unique = {''.join(c.split()).casefold() for c in criteria}
            require(len(criteria) >= 8 and len(unique) == len(criteria), f'{key} 须有至少 8 项不同的验收标准')
        if protocol >= 6 and kind == 'regular':
            scenario = task.get('scenario')
            require(isinstance(scenario, dict) and scenario.get('kind') in ('feature', 'defect'),
                    f'{key} 须登记需求开发或缺陷修复业务场景 scenario')
            check_business_baseline(root, key, scenario, defect=scenario['kind'] == 'defect')
        if kind in PRACTICAL or protocol >= 6:
            sources = task.get('criterion_sources')
            require(isinstance(sources, list) and len(sources) == len(criteria), f'{key} 每项须登记判据来源')
            for item in sources:
                require(isinstance(item, dict) and isinstance(item.get('type'), str) and item['type'].strip() and
                        isinstance(item.get('basis'), str) and item['basis'].strip(), f'{key} 缺少判据依据')
                if item['type'] not in ORIGINS:
                    require(protocol >= 6 and isinstance(item.get('label'), str) and item['label'].strip(),
                            f'{key} 自定义判据来源须提供 label')
                if protocol >= 6 and item['type'] in ('guide', 'extension'):
                    require(isinstance(item.get('guide'), str) and item['guide'].strip(), f'{key} 须登记指南章节')
                    quote = item.get('quote')
                    require(isinstance(quote, str) and quote.strip() and quote.strip().replace('\r\n', '\n') in guide_content,
                            f'{key} 判据原文须能定位到冻结指南')
                elif item['type'] == 'extension':
                    require(isinstance(item.get('guide'), str) and item['guide'].strip(),
                            f'{key} 延伸项须注明用于推导的指南条目')
        require(isinstance(task['points'], list) and all(isinstance(v, str) and v.strip() for v in task['points']),
                f'{key} points 格式无效')
        mandatory = task.get('required', list(range(1, len(criteria) + 1)))
        require(mandatory and all(type(i) is int and 1 <= i <= len(criteria) for i in mandatory),
                f'{key} 必过项编号无效')
        if kind in PRACTICAL:
            require(len(set(mandatory)) >= 8, f'{key} 至少 8 项须参与交付验收，观察项另列')
            require(any(sources[i-1]['type'] == 'extension' for i in mandatory),
                    f'{key} 必过项须包含根据指南推导的业务验收项')
        if p['phase'] == 'formal' and kind == 'defect' and (protocol >= 4 or (protocol == 3 and 'defect_case' in task)):
            check_defect_case(root, task, mandatory, guide_text)
        require(type(task.get('repeats', 1)) is int and task.get('repeats', 1) > 0, f'{key} 重复数无效')
    if p['phase'] != 'formal':
        return p
    supplement = 'previous_report_sha256' in p
    if supplement:
        frozen = p['previous_report_sha256']
        require(isinstance(frozen, str) and re.fullmatch(r'[0-9a-f]{64}', frozen), '补充轮须冻结原正式报告摘要')
    if protocol < 3:
        if protocol == 2 or kinds.intersection(PRACTICAL):
            require(protocol == 2 and PRACTICAL.keys() <= kinds and (supplement or 'regular' in kinds),
                    '历史实作计划与登记协议不一致')
        return p
    if supplement:
        require(kinds <= PRACTICAL.keys(), '补充轮只登记本次选定的实作题')
        if protocol >= 4:
            require('tier' not in p, '实作加测须单列，不占常规正式轮档位')
        if not archived:
            name = p.get('previous_report', '../正式轮对比报告.html')
            require(isinstance(name, str) and name.strip() and not PureWindowsPath(name).anchor,
                    'previous_report 须使用相对路径')
            previous = (root/name).resolve()
            require(previous.is_file() and previous.suffix.lower() == '.html' and previous.parent in root.resolve().parents,
                    '补充轮须对应已有正式报告，并放在其目录下的子目录')
            content = previous.read_bytes()
            require(digest(content) == frozen, '已有正式报告与登记的摘要不一致')
            require(re.search(r'<title>[^<]*正式[^<]*</title>', content.decode('utf-8-sig')) and b'</main>' in content,
                    '补充轮须关联正式 HTML 报告')
    else:
        require(kinds == {'regular'} and 'previous_report' not in p,
                '基础正式轮只登记常规题。选定的加测题另冻计划并登记原正式报告摘要')
        if protocol >= 4:
            check_formal_plan(p, guide_text)
    if protocol >= RESUME_PROTOCOL:
        check_resume(root, p)
    return p


def candidate_ready(raw, plan, chat):
    if plan.get('protocol', 1) >= RESUME_PROTOCOL:
        require(raw.strip(), '正式发题须有非空的原生握手日志')
        require(chat != plan['resume']['chat'], '续接验证会话不能复用为正式候选')
    settings = adapter_for(plan).check_ready(raw, plan, chat)
    require(isinstance(settings, dict), '宿主握手须返回可比较的设置字典')
    return settings


def session_plan(plan, state, before):
    """从已封存的握手重查主会话，供快照和报告核对后续事件。"""
    require(state.get('agent', plan.get('agent', 'codex')) == plan.get('agent', 'codex'), '开场宿主与预登记不同')
    require(state['log_sha256'] == digest(before), '开场日志被改写')
    settings = candidate_ready(before, plan, state['chat'])
    if 'agent' in state:
        require(settings == state['settings'], '开场记录的宿主设置与原生日志不同')
    return dict(plan, chat=state['chat'], settings=settings)


def business_rows(adapter, raw, before, plan):
    require(raw.startswith(before) and len(raw) > len(before), '业务日志与开场证据不连续')
    suffix = raw[len(before):]
    if before and not before.endswith((b'\n', b'\r')):
        require(suffix.startswith((b'\n', b'\r')), '握手与业务事件须分行保存')
        suffix = suffix[2:] if suffix.startswith(b'\r\n') else suffix[1:]
    events = list(adapter.events(suffix))
    require(len(events) == len(suffix.splitlines()), '宿主解析后的事件数量和原始行数不同')
    adapter.check_model(events, plan)
    return list(enumerate(events, len(before.splitlines()) + 1))


def check_resume(root, plan):
    proof = plan.get('resume')
    require(isinstance(proof, dict) and proof.get('mode') in ('auto', 'manual'), '缺少发题前的原会话续接证明')
    require(all(isinstance(proof.get(k), str) and proof[k].strip() for k in ('entry', 'chat')),
            '续接证明须登记实际入口和原生会话 ID')
    if proof['mode'] == 'manual':
        consent = proof.get('consent')
        require(isinstance(consent, dict) and all(isinstance(consent.get(k), str) and consent[k].strip()
                                                for k in ('reply', 'source')),
                '手动续接须登记用户的明确同意和会话来源')

    before = local_file(root, proof.get('before')).read_bytes()
    after = local_file(root, proof.get('after')).read_bytes()
    require(before.strip(), '续接证明须包含非空的原生握手日志')
    require(digest(before) == proof.get('before_sha256') and digest(after) == proof.get('after_sha256'),
            '续接原生日志与预登记摘要不符')
    adapter = adapter_for(plan)
    chat = proof['chat']
    settings = adapter.check_ready(before, plan, chat)
    require(isinstance(settings, dict), '续接验证须取得可比较的握手设置')
    rows = business_rows(adapter, after, before, dict(plan, chat=chat, settings=settings))
    inputs = adapter.measure(rows, {})['inputs']
    reply = adapter.last_reply(rows)
    require(len(inputs) == 1 and inputs[0][1] == RESUME_PROMPT and reply is not None and
            reply[0] > inputs[0][0] and reply[1].strip() == RESUME_REPLY,
            '续接证明须包含发送到原会话的验证消息和相应最终答复')


def continuation_after(results, end):
    records = results.get('continue_after', {})
    choice = records.get(str(end)) if isinstance(records, dict) else None
    require(isinstance(choice, dict) and choice.get('decision') == 'continue'
            and all(isinstance(choice.get(k), str) and choice[k].strip() for k in ('reply', 'source')),
            f'须记录累计 {end} 轮报告交付后用户的明确继续决定、答复原文和会话来源')
    return {k: choice[k] for k in ('decision', 'reply', 'source')}


def check_previous_stage(root, plan, task_id, repeat):
    if 'tier' not in plan:
        return
    schedule = scheduled_pairs(plan)
    previous = schedule.index((task_id, repeat)) // 3 * 3
    if previous:
        checkpoint = root/'stages'/str(previous)
        metrics = checkpoint/'metrics.json'
        require(metrics.is_file() and (checkpoint/'正式轮对比报告.html').is_file(),
                f'发题前须先生成第 {previous // 3} 轮（累计 {previous} 项）的报告，并取得用户继续决定')
        record = read_json(metrics)
        require(record.get('through') == previous and record.get('plan_sha256') == digest((root/'plan.json').read_bytes()),
                '前阶段报告与本轮冻结计划不一致')
        result = root/'results.json'
        continuation_after(read_json(result) if result.is_file() else {}, previous)


def preflight(args):
    root = args.round_dir.resolve()
    plan = load_plan(root)
    task = next((t for t in plan['tasks'] if t['id'] == args.task), None)
    require(task and 1 <= args.repeat <= task.get('repeats', 1), '运行不在预登记任务内')
    check_previous_stage(root, plan, args.task, args.repeat)
    raw = args.log.read_bytes()
    settings = candidate_ready(raw, plan, args.chat)
    baselines, resources, locations = expected_resources(plan, task), {}, {}
    candidate_refs = {}
    for entry in getattr(args, 'resource_ref', ()):
        name, sep, ref = entry.partition('=')
        require(sep and name in baselines and name not in candidate_refs and ref.strip()
                and len(ref.splitlines()) == 1 and ref == ref.strip(), f'资源引用须对应已登记资源且为单行：{name}')
        candidate_refs[name] = ref
    custom_rules = plan.get('instructions', '')
    require(isinstance(custom_rules, str), 'instructions 应填写共同规程资源名或原有规程文本')
    custom_rules = custom_rules.replace('\r\n', '\n').strip()
    rules_ref = None
    for entry in args.resource:
        name, sep, source = entry.partition('=')
        require(sep and name in baselines and name not in resources, f'未登记或重复的资源：{entry}')
        src = Path(source).resolve(strict=True)
        path_id = digest(str(src).encode('utf8'))
        if src.is_file():
            data = src.read_bytes()
            file_hash = digest(data)
            require(file_hash not in (plan['guide_sha256'], plan.get('guide_text_sha256')),
                    '目标指南或其文本导出不能登记为两组共同材料')
            state = {'version': 'sha256:' + file_hash, 'path_id': path_id,
                     'reference': candidate_refs.get(name, f'[{name}](<{src.as_posix()}>)')}
            if custom_rules and name in plan['baseline']:
                if name == custom_rules:
                    rules_ref = name
                elif custom_rules not in baselines and data.decode('utf-8-sig', errors='replace').replace('\r\n', '\n').strip() == custom_rules:
                    rules_ref = name
        else:
            def git(*cmd):
                return subprocess.check_output(['git', '-C', str(src), *cmd]).decode('utf8').strip()
            require(Path(git('rev-parse', '--show-toplevel')).resolve() == src, f'{name} 应指向实验仓根目录')
            git_dir = (src / git('rev-parse','--git-dir')).resolve()
            common_dir = (src / git('rev-parse','--git-common-dir')).resolve()
            require(git_dir != common_dir, f'{name} 应使用独立实验工作树。可从已有隔离仓创建')
            status = git('status', '--porcelain=v1', '--untracked-files=all')
            branch = git('symbolic-ref', '--short', 'HEAD')
            require(branch and not status, f'{name} 分支无效或工作树不干净')
            require(not root.is_relative_to(src), '评估材料不能位于候选代码工作树中')
            state = {'version': git('rev-parse', 'HEAD'), 'branch': branch, 'porcelain': status, 'path_id': path_id}
        require(state['version'] == baselines[name], f'基线不符：{name}')
        if name in candidate_refs and 'branch' in state:
            state['reference'] = candidate_refs[name]
        resources[name] = state
        locations[name] = candidate_refs.get(name, src.as_posix())
    require(resources.keys() == baselines.keys(), '未核完所有仓库/共同文件')
    require((args.group == 'B') == bool(args.guide_copy), '只有 B 提供指南副本或引用的已下载快照')
    marker = None
    if args.guide_copy:
        require(digest(args.guide_copy.read_bytes()) == plan['guide_sha256'], 'B 组可访问的指南版本不符')
        marker = args.reference or f'[开发指南](<{args.guide_copy.resolve().as_posix()}>)'
        require('\n' not in marker and '\r' not in marker, '指南引用应为单行文档链接或文件引用')
    parent = root / 'preflight'
    dest = parent / f'{args.task}.{args.repeat}.{args.group}'
    require(not dest.exists(), f'已保留开场记录：{dest.name}')
    plan_sha256 = digest((root / 'plan.json').read_bytes())
    for saved in parent.glob('*/state.json'):
        other = read_json(saved)
        require(other['plan_sha256'] == plan_sha256, '本轮第一组发题后预登记已变化')
        require(other['chat'] != args.chat, '同一聊天不能重复用于配对')
        if (other['task'], other['repeat']) == (args.task, args.repeat):
            counterpart = session_plan(plan, other, (saved.parent / 'session.jsonl').read_bytes())
            require(settings == counterpart['settings'], 'A/B 握手的宿主运行设置不同')
        old = {v['path_id'] for v in other['resources'].values() if 'branch' in v}
        require(not any(v['path_id'] in old for v in resources.values()), '复用了其他运行的代码工作树')
    parent.mkdir(exist_ok=True)
    if custom_rules:
        require(rules_ref is not None, '将 instructions 保存为两组同版本的共同文件，通过 --resource 提供引用')
    instructions = (
        '这是资料齐备的独立实作。仅使用本消息列出的工作区、资料和既有构建依赖，独立完成，不委派。'
        '请勿访问全局记忆（包括 MEMORY.md）、历史聊天、Git 历史、原始仓或其他候选工作区。'
        '改动限本组分配的目录，不提交或推送。'
    )
    if rules_ref:
        instructions += f'\n先阅读共同资料《{rules_ref}》，按其工程规程执行。'
    references = []
    for name in sorted(locations):
        if 'branch' in resources[name]:
            references.append(f'工作树 {name}：{locations[name]}')
        else:
            label = '本题资料引用' if name in task.get('attachments', {}) else '共同资料引用'
            references.append(label + '：' + resources[name]['reference'])
    opening = task['prompt'].strip() + '\n\n' + instructions + '\n' + '\n'.join(references)
    if marker:
        opening += '\n开发指南引用：' + marker
    state = dict(agent=plan['agent'], settings=settings, opening_sha256=digest(opening.encode('utf8')), task=args.task, repeat=args.repeat, group=args.group, chat=args.chat, model=plan['model'],
                 effort=plan['effort'], resources=resources, reference=marker,
                 guide_sha256=plan['guide_sha256'] if marker else None, log_sha256=digest(raw),
                 plan_sha256=plan_sha256, utc=datetime.now(timezone.utc).isoformat())
    with tempfile.TemporaryDirectory(dir=parent) as tmp:
        folder = Path(tmp) / 'start'
        folder.mkdir()
        (folder / 'session.jsonl').write_bytes(raw)
        (folder / 'opening.txt').write_bytes(opening.encode('utf8'))
        write_json(folder / 'state.json', state)
        folder.rename(dest)
    print(dest)


def __getattr__(name):
    """保留历史 Codex 归档辅助脚本使用的导入名。"""
    if name in {'READY', 'CALL', 'OUTPUT', 'plain', 'events', 'inputs', 'check_model',
                'check_ready', 'timestamp', 'usage', 'measure'}:
        return getattr(adapter_for({}), name)
    raise AttributeError(name)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description='业务发题前验证原生握手、模型及各仓基线，原子保存开场证据。')
    cli.add_argument('round_dir', type=Path)
    cli.add_argument('task')
    cli.add_argument('group', choices=['A', 'B'])
    cli.add_argument('--repeat', type=int, default=1)
    cli.add_argument('--chat', required=True)
    cli.add_argument('--log', type=Path, required=True)
    cli.add_argument('--resource', action='append', required=True, metavar='名称=实验仓根目录或共同文件')
    cli.add_argument('--resource-ref', action='append', default=[], metavar='名称=被测端路径或固定版本链接',
                     help='与评估端路径不同时使用。--resource 仍用于核对挂载工作树或冻结文件的版本。')
    cli.add_argument('--guide-copy', type=Path)
    cli.add_argument('--reference', help='B 开场使用的等价文件引用。默认使用该组可读副本的路径')
    try:
        preflight(cli.parse_args())
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as exc:
        cli.exit(2, f'开场核验失败：{exc}\n')
