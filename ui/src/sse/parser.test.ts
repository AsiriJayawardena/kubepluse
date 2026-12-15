import { describe, expect, it, vi } from 'vitest';

import { SseParser, type SseMessage } from './parser';

function parse(...chunks: string[]) {
  const messages: SseMessage[] = [];
  const retries: number[] = [];
  const parser = new SseParser({ onMessage: (m) => messages.push(m), onRetry: (ms) => retries.push(ms) });
  for (const chunk of chunks) parser.push(chunk);
  return { messages, retries, parser };
}

describe('SseParser', () => {
  it('dispatches an event with its type, id and data, as core sends it', () => {
    const { messages, parser } = parse('id: 42\nevent: finding.created\ndata: {"id":"f_1"}\n\n');

    expect(messages).toEqual([{ id: '42', event: 'finding.created', data: '{"id":"f_1"}' }]);
    expect(parser.lastEventId).toBe('42');
  });

  it('ignores comments (core heartbeats) and applies retry', () => {
    const { messages, retries } = parse('retry: 5000\n\n: heartbeat\n\n');

    expect(messages).toEqual([]);
    expect(retries).toEqual([5000]);
  });

  it('ignores a retry that is not all digits', () => {
    expect(parse('retry: 5s\n\n').retries).toEqual([]);
  });

  it('joins multi-line data with newlines and defaults the type to message', () => {
    expect(parse('data: one\ndata: two\n\n').messages).toEqual([{ id: '', event: 'message', data: 'one\ntwo' }]);
  });

  it('handles events split across chunks, including a CRLF split between chunks', () => {
    const { messages } = parse('event: change.rec', 'orded\r', '\ndata: {"a"', ':1}\r\n\r\n');

    expect(messages).toEqual([{ id: '', event: 'change.recorded', data: '{"a":1}' }]);
  });

  it('accepts CR-only line endings, dispatching without waiting for the next chunk', () => {
    expect(parse('event: x\rdata: y\r\r').messages).toEqual([{ id: '', event: 'x', data: 'y' }]);
  });

  it('does not read a CRLF split across chunks as two line ends', () => {
    // If the LF counted as a second line end, the blank line would dispatch "a" early.
    const { messages } = parse('data: a\r', '\ndata: b\r\n\r\n');
    expect(messages).toEqual([{ id: '', event: 'message', data: 'a\nb' }]);
  });

  it('keeps the last event id across messages, and sets it even for an event with no data', () => {
    const { messages, parser } = parse('id: 7\ndata: a\n\n', 'data: b\n\n', 'id: 9\n\n');

    expect(messages.map((m) => m.id)).toEqual(['7', '7']);
    expect(parser.lastEventId).toBe('9');
  });

  it('ignores an id containing NUL, and unknown fields', () => {
    const onMessage = vi.fn();
    const parser = new SseParser({ onMessage });
    parser.push('id: 1\n\nid: a\0b\nfoo: bar\ndata: x\n\n');

    expect(onMessage).toHaveBeenLastCalledWith({ id: '1', event: 'message', data: 'x' });
  });

  it('does not dispatch an event until its blank line arrives', () => {
    const { messages } = parse('event: x\ndata: y\n');
    expect(messages).toEqual([]);
  });
});
