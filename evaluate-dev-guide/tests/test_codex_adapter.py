import copy
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from adapter_loader import adapter_for

codex = adapter_for({'agent': 'codex'})
plan = {'model': 'test', 'effort': 'medium'}


def event(kind, **payload):
    return {'type': kind, 'payload': payload}


def handshake(chat='chat'):
    return [
        event('session_meta', id=chat, cwd='/experiments/' + chat),
        event('event_msg', type='task_started', turn_id='ready'),
        event('turn_context', turn_id='ready', approval_policy='never', **plan),
        event('response_item', type='message', role='developer', content='Shared instructions for /experiments/' + chat),
        event('event_msg', type='user_message', message=codex.READY),
        event('response_item', type='message', role='assistant', phase='final_answer', content='就绪'),
        event('event_msg', type='task_complete', turn_id='ready'),
    ]


def ready(rows):
    raw = b''.join(json.dumps(row).encode() + b'\n' for row in rows)
    return codex.check_ready(raw, plan, rows[0]['payload']['id'])


def record(response, counts, **extra):
    return event('token_usage_record', turn_id='t', response_id=response, usage=counts, **extra)


def usage(*rows):
    return codex.usage(list(enumerate(rows, 1)))


class CodexEvidenceTest(unittest.TestCase):
    def test_inherited_and_incomplete_handshakes(self):
        for extra in ({'history_base': {'thread_id': 'chat', 'end_ordinal_exclusive': 17}},
                      {'source': {'subagent': {'thread_spawn': {'parent_thread_id': 'elsewhere'}}}},
                      {'thread_source': 'subagent'}):
            with self.subTest(extra=extra):
                rows = handshake()
                rows[0]['payload'].update(extra)
                with self.assertRaises(ValueError):
                    ready(rows)
        for change in ('reply-first', 'other-turn', 'other-output', 'compaction', 'extra-user'):
            with self.subTest(change=change):
                rows = handshake()
                if change == 'reply-first':
                    rows[4], rows[5] = rows[5], rows[4]
                elif change == 'other-turn':
                    rows[-1]['payload']['turn_id'] = 'another'
                elif change == 'compaction':
                    rows.insert(2, event('compacted', message='prior transcript'))
                elif change == 'extra-user':
                    rows.insert(3, event('event_msg', type='user_message', message='# AGENTS.md instructions\nOld task.'))
                else:
                    rows.insert(3, event('response_item', type='function_call_output', output='old task'))
                with self.assertRaises(ValueError):
                    ready(rows)

    def test_shared_context_compare_ignores_only_chat_specific_locations(self):
        other = handshake('other')
        self.assertEqual(ready(handshake()), ready(other))
        other[3]['payload']['content'] += ' Extra business fact.'
        self.assertNotEqual(ready(handshake()), ready(other))

    def test_delegation_envelope_does_not_prove_a_file_read(self):
        rows = [event('response_item', type='function_call_output', name=name, output='cited passage')
                for name in ('send_message_to_thread', 'read_file')]
        self.assertEqual([codex.tool_output(row) for row in rows], ['', 'cited passage'])

    def test_changed_session_model_effort_or_permissions_are_detected(self):
        base = handshake()
        context = dict(plan, chat='chat', settings=ready(base))
        for bad in (event('event_msg', type='task_started', turn_id='other'),
                    event('session_meta', id='other'),
                    event('token_usage_record', model='unexpected', thread_id='chat'),
                    event('token_usage_record', model='test', thread_id='other'),
                    event('event_msg', type='thread_settings_applied', thread_settings={'reasoning_effort': 'low'}),
                    event('turn_context', turn_id='ready', approval_policy='on-request', **plan)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                codex.check_model(base[1:] + [bad], context)

    def test_inclusive_input_with_cache_creation_and_missing_read_count(self):
        first = record('a', dict(input_tokens=20, cached_input_tokens=7, cache_write_input_tokens=4, output_tokens=3))
        second = record('b', dict(input_tokens=10, cache_write_input_tokens=2, output_tokens=2))
        self.assertEqual(usage(first, first), {'input': 20, 'uncached': 13, 'output': 3})
        self.assertEqual(usage(first, second), {'input': 30, 'uncached': None, 'output': 5})
        missing_output = copy.deepcopy(first)
        del missing_output['payload']['usage']['output_tokens']
        self.assertEqual(usage(missing_output), {'input': 20, 'uncached': 13, 'output': None})

    def test_missing_native_response_inside_a_covered_turn(self):
        count = dict(input_tokens=10, cached_input_tokens=5, output_tokens=2)
        final = record('last', count, turn_token_usage=dict(input_tokens=25, cached_input_tokens=7, output_tokens=3))
        start = event('event_msg', type='task_started', turn_id='t')
        self.assertIsNone(usage(start, final))
        first = record('first', count, thread_token_usage=count)
        mirror = event('event_msg', type='token_count', info={'total_token_usage': dict(count, input_tokens=30)})
        self.assertIsNone(usage(start, first, mirror))
