"""Test fixture for a host whose native archive uses tagged arrays."""
import json


def events(raw):
    return [json.loads(line) for line in raw.splitlines()]


def check_ready(raw, plan, chat):
    if events(raw) != [['ready', chat, plan['model'], plan['effort']]]:
        raise ValueError('unexpected handshake')
    return {'host': 'fixture'}


def check_model(records, plan):
    expected = ['model', plan['model'], plan['effort']]
    if records[0] != expected or any(row != expected for row in records[1:] if row[0] == 'model'):
        raise ValueError('unexpected model')


def last_reply(rows):
    return next(((n, row[1]) for n, row in reversed(rows) if row[0] == 'reply'), None)


def tool_output(row):
    return row[1] if row[0] == 'tool' else ''


def measure(rows, stage):
    asks = [(n, row[1]) for n, row in rows if row[0] == 'ask']
    end = next(row for _, row in reversed(rows) if row[0] == 'done')
    return dict(inputs=asks, intervention_lines=[n for n, _ in asks[1:]], interventions=len(asks) - 1,
                business_messages=len(asks), visible=sum(row[0] == 'reply' for _, row in rows),
                calls=sum(row[0] == 'tool' for _, row in rows), seconds=end[1], usage=end[2])
