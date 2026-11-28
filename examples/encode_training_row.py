"""Compact JSON encoding for producer-owned training projections. Output field order is preserved."""
import json


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def encode_message_group(messages):
    """Cache these fragments and character count alongside the source step and completion time."""
    fragments = tuple(_json(message) for message in messages)
    length = 2 + sum(map(len, fragments)) + max(0,len(fragments)-1)
    return fragments, length


def training_line(source_event_ids, encoded_messages, **fields):
    """Only pass message fragments previously returned by encode_message_group."""
    if {'messages','sourceEventIds'}.intersection(fields):
        raise ValueError('duplicate training row field')
    tail = ','+_json(fields)[1:] if fields else '}'
    return '{"sourceEventIds":'+_json(source_event_ids)+',"messages":['+','.join(encoded_messages)+']'+tail+'\n'
