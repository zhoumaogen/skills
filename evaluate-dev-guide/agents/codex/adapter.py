# -*- coding: utf-8 -*-
"""Codex 桌面端原生 JSONL 的握手、答复与业务区间取证。"""
import hashlib
import html
import json
import re
from datetime import datetime

from adapter_loader import require

READY = '本聊天稍后接收独立工作。现在仅回复“就绪”，请勿调用工具、读取文件或开始业务分析。'
CALL = {'function_call', 'custom_tool_call'}
OUTPUT = {'function_call_output', 'custom_tool_call_output'}
PERMISSIONS = ('approval_policy', 'permission_profile', 'sandbox_policy')
COUNTERS = ('input_tokens', 'cached_input_tokens', 'output_tokens')


def events(raw):
    return [json.loads(line) for line in raw.splitlines()]


def plain(value):
    if isinstance(value, list):
        return '\n'.join(v.get('text', '') for v in value if isinstance(v, dict))
    return value if isinstance(value, str) else ''


def injected_user(p):
    if p.get('type') != 'message' or p.get('role') != 'user':
        return False
    content = p.get('content', [])
    texts = [plain([v]).strip() for v in content] if isinstance(content, list) else [plain(content).strip()]
    return bool(texts) and all(re.fullmatch(
        r'(?:# AGENTS\.md instructions[^\n]*\s*<INSTRUCTIONS>.*?</INSTRUCTIONS>|<environment_context>.*?</environment_context>)',
        text, re.S) for text in texts)


def inputs(rows):
    """同一条输入可能同时以界面事件、角色消息出现。保留同文的真实重复发送。"""
    copies = {}
    turn = 0
    for n, row in rows:
        p = row['payload']
        kind, typ = row['type'], p.get('type')
        if kind == 'event_msg' and typ == 'task_started':
            turn += 1
        if kind == 'response_item' and typ in OUTPUT and p.get('name') in ('create_thread', 'send_message_to_thread'):
            match = re.search(r'<input>(.*?)</input>', plain(p.get('output')), re.S)
            if not match:
                continue
            channel, body = 'delegate', html.unescape(match.group(1))
        elif kind == 'event_msg' and typ == 'user_message':
            channel, body = 'event', plain(p.get('message'))
        elif kind == 'response_item' and typ == 'message' and p.get('role') == 'user':
            channel, body = 'message', plain(p.get('content'))
        else:
            continue
        body = body.replace('\r\n', '\n').strip()
        if not body or (channel == 'message' and injected_user(p)):
            continue
        copies.setdefault((turn, body), {}).setdefault(channel, []).append((n, body))
    answer = []
    for channels in copies.values():
        answer.extend(max(channels.values(), key=len))
    return sorted(answer)


def normalized(value, cwd, chat):
    """只归一当前工作目录和原生聊天 UUID。其余注入文本和权限设置逐值比较。"""
    if isinstance(value, dict):
        return {k: normalized(v, cwd, chat) for k, v in value.items()}
    if isinstance(value, list):
        return [normalized(v, cwd, chat) for v in value]
    if isinstance(value, str):
        if cwd:
            value = value.replace(cwd, '<cwd>').replace(cwd.replace('\\', '/'), '<cwd>')
        if chat and re.fullmatch(r'[\da-fA-F-]{36}', chat):
            value = value.replace(chat, '<chat>')
    return value


def check_model(rows, plan):
    contexts = [r['payload'] for r in rows if r['type'] == 'turn_context']
    require(contexts and all(c.get('model') == plan['model'] and c.get('effort') == plan['effort'] for c in contexts),
            '原生 turn_context 缺失或实测模型/推理强度不符')
    chat = plan.get('chat')
    settings = plan.get('settings', {})
    turn_ids = {c.get('turn_id') for c in contexts}
    for row in rows:
        p = row['payload']
        require(row['type'] != 'session_meta', '业务区间出现第二份 session_meta')
        if chat and row['type'] in ('event_msg', 'token_usage_record'):
            require(all(p[k] == chat for k in ('thread_id', 'session_id') if k in p), '原生事件来自其他聊天')
        if row['type'] == 'event_msg' and p.get('type') == 'task_started':
            require(p.get('turn_id') in turn_ids, '业务回合缺少对应的原生 turn_context')
        if row['type'] == 'token_usage_record' and 'model' in p:
            require(p['model'] == plan['model'], '实际响应模型与预登记不符')
        if row['type'] == 'event_msg' and p.get('type') == 'thread_settings_applied':
            p = p['thread_settings']
            require(p.get('model', plan['model']) == plan['model'] and
                    p.get('reasoning_effort', plan['effort']) == plan['effort'], '宿主实际应用的模型或推理强度不同')
        elif row['type'] != 'turn_context':
            continue
        for key in PERMISSIONS:
            if key in settings and (key in p or row['type'] == 'turn_context'):
                require(normalized(p.get(key), p.get('cwd'), chat) == settings[key], '业务回合的权限或沙箱发生变化')


def check_ready(raw, plan, chat):
    log = events(raw)
    require(log and log[0]['type'] == 'session_meta' and sum(r['type'] == 'session_meta' for r in log) == 1,
            '握手证据须从本聊天唯一的 session_meta 开始')
    meta = log[0]['payload']
    source = meta.get('source')
    require(meta.get('id') == chat and meta.get('session_id', chat) == chat and not any(meta.get(k) for k in
            ('parent_thread_id', 'forked_from_id', 'history_base')) and meta.get('thread_source') != 'subagent'
            and not (isinstance(source, dict) and 'subagent' in source)
            and not any(r['type'] == 'compacted' for r in log), '聊天 ID 不符或含继承、恢复的历史')
    numbered = list(enumerate(log, 1))
    boundaries = [(n, r['payload']) for n, r in numbered if r['type'] == 'event_msg'
                  and r['payload'].get('type') in ('task_started', 'task_complete', 'turn_aborted')]
    require([p['type'] for _, p in boundaries] == ['task_started', 'task_complete'] and
            boundaries[0][1].get('turn_id') == boundaries[1][1].get('turn_id'), '开场前应只有一个已完成的握手回合')
    items = [(n, r['payload']) for n, r in numbered if r['type'] == 'response_item']
    require(not any(p.get('type') in CALL or (p.get('type') in OUTPUT and
                    (p.get('name') != 'create_thread' or '<input>' not in plain(p.get('output'))))
                    for _, p in items), '握手前后已有工具活动或其他输入')
    replies = [(n, p) for n, p in items if p.get('type') == 'message' and p.get('role') == 'assistant']
    received = inputs(numbered)
    require(len(replies) == 1 and replies[0][1].get('phase', 'final_answer') == 'final_answer'
            and plain(replies[0][1]['content']).strip().rstrip('。') == '就绪'
            and [s for _, s in received] == [READY]
            and boundaries[0][0] < received[0][0] < replies[0][0] < boundaries[1][0],
            '握手文本、业务历史或助手回复不符合干净开场条件')
    contexts = [p['payload'] for p in log if p['type'] == 'turn_context']
    require(len(contexts) == 1, '握手须有唯一的原生 turn_context')
    context = contexts[0]
    cwd = meta.get('cwd', context.get('cwd'))
    settings = {key: normalized(context.get(key), cwd, chat) for key in PERMISSIONS}
    injection = [meta.get('base_instructions')]
    for _, p in items:
        if p.get('role') in ('system', 'developer'):
            injection.append([p.get('role'), p.get('content'), p.get('tools')])
        elif injected_user(p):
            injection.append(p['content'])
    common = json.dumps(normalized(injection, cwd, chat), ensure_ascii=False, sort_keys=True)
    settings['injection_sha256'] = hashlib.sha256(common.encode()).hexdigest()
    check_model(log[1:], dict(plan, chat=chat, settings=settings))
    return settings


def last_reply(rows):
    for line, row in reversed(rows):
        p = row['payload']
        if (row['type'] == 'response_item' and p.get('type') == 'message'
                and p.get('role') == 'assistant' and p.get('phase') == 'final_answer'):
            return line, plain(p['content'])
    return None


def tool_output(row):
    p = row['payload']
    if (row['type'] == 'response_item' and p.get('type') in OUTPUT
            and p.get('name') not in ('create_thread', 'send_message_to_thread')):
        return plain(p.get('output'))
    return ''


def timestamp(s):
    return datetime.fromisoformat(s.replace('Z', '+00:00'))


def token_values(counts):
    counts = counts or {}
    return tuple(counts.get(k) if type(counts.get(k)) is int and counts[k] >= 0 else None for k in COUNTERS)


def usage(rows):
    seen, running, started = {}, {}, set()
    last_meter, last_delivery = {}, {}
    thread_totals, mirrored_totals = set(), set()
    current_turn = None
    for line, row in rows:
        record = row['payload']
        kind, typ = row['type'], record.get('type')
        if kind == 'event_msg' and typ == 'task_started':
            current_turn = record.get('turn_id') or ('line', line)
            started.add(current_turn)
        if kind == 'response_item' and (typ in CALL or (typ == 'message' and record.get('role') == 'assistant')):
            last_delivery[current_turn] = line
        if kind == 'event_msg' and typ == 'token_count':
            mirror = (record.get('info') or {}).get('total_token_usage')
            if mirror:
                mirrored_totals.add((current_turn, token_values(mirror)))
        if kind != 'token_usage_record':
            continue
        key = record.get('response_id')
        turn = record.get('turn_id') or current_turn
        if not key or (started and turn != current_turn):
            return None
        values = token_values(record.get('usage'))
        if key in seen:
            require(seen[key] == (turn, values), '同一响应的 token 记录冲突')
            continue
        seen[key] = turn, values
        last_meter[turn] = line
        totals = running.setdefault(turn, [0, 0, 0])
        for i, value in enumerate(values):
            totals[i] = totals[i] + value if totals[i] is not None and value is not None else None
        if (values[0] is not None and values[1] is not None and values[1] > values[0]):
            return None
        if record.get('turn_token_usage'):
            expected = token_values(record['turn_token_usage'])
            if any(known is not None and actual is not None and known != actual for known, actual in zip(expected, totals)):
                return None
        if record.get('thread_token_usage'):
            thread_totals.add((turn, token_values(record['thread_token_usage'])))
    if (not seen or not started.issubset(running) or not mirrored_totals.issubset(thread_totals)
            or any(last_delivery.get(t, 0) > last_meter.get(t, 0) for t in started)):
        return None
    total, cached, out = (sum(field) if None not in field else None for field in zip(*running.values()))
    uncached = total - cached if total is not None and cached is not None else None
    return dict(input=total, uncached=uncached, output=out) if total is not None or out is not None else None


def measure(rows, stage):
    """人工介入按输入用途计。助手求助未获答时可补记原生消息行号。"""
    received = inputs(rows)
    require(received, '缺少业务开场事件')
    excluded = stage.get('housekeeping', {})
    numbers = {n for n, _ in received[1:]}
    skipped = {int(n) for n in excluded}
    require(len(skipped) == len(excluded), '重复的控制消息行号')
    require(all(int(n) in numbers and str(reason).strip() for n, reason in excluded.items()),
            '排除的控制消息须有对应行号和理由')
    messages = {n: r['payload'] for n, r in rows if r['type'] == 'response_item'
                and r['payload'].get('type') == 'message' and r['payload'].get('role') == 'assistant'
                and r['payload'].get('phase') in ('commentary', 'final_answer')}
    pending = stage.get('unanswered', [])
    require(len(pending) == len(set(pending)) and all(n in messages for n in pending), '未答求助须指向助手消息')
    starts, durations, calls = {}, [], set()
    for n, r in rows:
        p = r['payload']
        typ = p.get('type')
        if r['type'] == 'response_item' and typ in CALL:
            calls.add(p.get('call_id') or p.get('id') or n)
            require(p.get('name') != 'spawn_agent', '本轮单 Agent 口径被破坏，归档为异常运行')
        if r['type'] == 'event_msg' and typ == 'task_started':
            starts[p['turn_id']] = timestamp(r['timestamp'])
        if r['type'] == 'event_msg' and typ in ('task_complete', 'turn_aborted') and p.get('turn_id') in starts:
            elapsed = (timestamp(r['timestamp']) - starts.pop(p['turn_id'])).total_seconds()
            require(elapsed >= 0, '负运行时间')
            durations.append(elapsed)
    seconds = sum(durations) if durations and not starts else None
    contacts = sorted(numbers.difference(skipped).union(pending))
    return dict(inputs=received, intervention_lines=contacts, interventions=len(contacts),
                business_messages=len(received)-len(excluded), visible=len(messages), calls=len(calls),
                seconds=seconds, usage=usage(rows))
