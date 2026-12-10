"""Build offline native-format examples for the same-session resume checks."""
import json

from evidence import READY, RESUME_PROMPT, RESUME_REPLY, digest


def resume_proof(root, plan, mode=None):
    chat = 'resume-probe'
    model, effort = plan['model'], plan['effort']
    if plan.get('log_format', plan['agent']) == 'codex':
        def event(kind, **payload):
            return {'type': kind, 'payload': payload}

        before = [
            event('session_meta', id=chat),
            event('event_msg', type='task_started', turn_id='setup'),
            event('turn_context', turn_id='setup', model=model, effort=effort),
            event('event_msg', type='user_message', message=READY),
            event('response_item', type='message', role='assistant', phase='final_answer', content='就绪'),
            event('event_msg', type='task_complete', turn_id='setup'),
        ]
        extra = [
            event('turn_context', turn_id='resume', model=model, effort=effort),
            event('event_msg', type='user_message', message=RESUME_PROMPT),
            event('response_item', type='message', role='assistant', phase='final_answer', content=RESUME_REPLY),
        ]
    else:
        settings = [mode] if mode is not None else []
        before = [['ready', chat, model, effort, *settings]]
        context = [chat, mode] if mode is not None else []
        extra = [['model', model, effort, *context], ['ask', RESUME_PROMPT], ['reply', RESUME_REPLY], ['done', 1, None]]

    record = dict(mode='auto', entry='fixture send', chat=chat)
    for key, rows in [('before', before), ('after', before + extra)]:
        path = root/f'resume-{key}.jsonl'
        data = ''.join(json.dumps(row) + '\n' for row in rows).encode('utf8')
        path.write_bytes(data)
        record.update({key: path.name, key + '_sha256': digest(data)})
    return record
