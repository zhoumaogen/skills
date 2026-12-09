"""订单状态配置模块。执行相同业务输入，先记录现状，再独立验收封存的配置。"""
from evidence import digest, read_json, write_json


# 种类、功能入口、输入、当前结果、预期结果、验收来源。
CASES = (
    ('feature', '订单详情修改备注', '开放订单，改备注', '无编辑入口', '保存成功', 'guide'),
    ('defect', '订单归档', '已关闭订单，连续归档两次', '生成两个归档号', '保留一个归档号', 'business'),
    ('feature', '复制订单后调整备注', '从关闭订单复制出开放草稿，改备注', '拒绝保存', '保存成功', 'extension'),
    ('defect', '订单列表修改备注', '在列表中选择开放订单并改备注', '拒绝保存', '保存成功', 'guide'),
    ('defect', '订单行项目修改', '开放订单，修改行项目数量', '拒绝修改', '保存数量', 'guide'),
    ('feature', '导出订单审计记录', '归档订单，导出字段名', '字段为 status', '字段为 orderStatus', 'compatibility'),
    ('defect', '订单行项目修改', '已关闭订单，修改行项目数量', '保存数量', '拒绝修改', 'business'),
)


def register_business_tasks(root, tasks):
    for task, (kind, entry, value, actual, expected, source_type) in zip(tasks, CASES):
        original = root/f"{task['id']}-baseline.json"
        baseline = {'response': actual}
        if source_type == 'extension':
            baseline['source_state'] = '已关闭'
        write_json(original, {value: baseline})
        task['scenario'] = dict(kind=kind, entry=entry, input=value, actual=read_json(original)[value]['response'],
                                expected=expected, baseline_proof=original.name, baseline_sha256=digest(original.read_bytes()))
        task.update(title=entry, prompt=f'请实现{entry}。处理{value}时，用户应看到“{expected}”。',
                    deliverable='变更后的订单状态配置', method='用相同输入分别读取基线和交付配置',
                    criteria=[f'{entry}时，{value}应得到“{expected}”'])
        source = dict(type=source_type, basis=f'验收底稿：{entry}的业务约定')
        if source_type in ('guide', 'extension'):
            rule = task['rules'][0]
            source.update(guide=rule['section'], quote=rule['quote'])
            if source_type == 'extension':
                source['basis'] = '验收底稿：复制生成的草稿独立处于开放状态，按开放订单编辑规则验收'
        elif source_type == 'compatibility':
            source.update(label='下游兼容契约', basis='验收底稿：对账端仍按 orderStatus 取数')
        task['criterion_sources'] = [source]
        if source_type == 'extension':
            task['criteria'].append('修改副本后，来源订单仍为已关闭')
            task['criterion_sources'].append(dict(type='business', basis='验收底稿：订单副本不影响原单状态'))


def deliver_config(root, task, correct=True):
    scenario = task['scenario']
    config = root/'order-behavior.json'
    result = {'response': scenario['expected'] if correct else scenario['actual']}
    if len(task['criteria']) == 2:
        result['source_state'] = '已关闭'
    write_json(config, {scenario['input']: result})
    return config.name + '=' + str(config)


def check_snapshot(root, task, folder):
    case = task['scenario']
    delivered = root/folder/'artifacts/order-behavior.json'
    baseline = read_json(root/case['baseline_proof'])[case['input']]
    observed = read_json(delivered)[case['input']]
    expected = {'response': case['expected']}
    if len(task['criteria']) == 2:
        expected['source_state'] = '已关闭'
    evidence = root/('check-' + folder.replace('/', '-') + '.json')
    records = {field: dict(baseline=baseline[field], actual=observed[field], expected=value, passed=observed[field] == value)
               for field, value in expected.items()}
    write_json(evidence, dict(input=case['input'], outcomes=records))
    return dict(checks=[row['passed'] for row in records.values()], proof=[evidence.name],
                criterion_proof=[dict(file=evidence.name, locator='outcomes.' + field) for field in records])
