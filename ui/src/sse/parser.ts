/**
 * Incremental parser for the `text/event-stream` format, following the WHATWG HTML "Server-sent
 * events" interpretation rules: lines end in CRLF, LF or CR; a blank line dispatches; lines that
 * start with ":" are comments (core's 15 s heartbeat); fields are event, data, id and retry.
 */
export interface SseMessage {
  /** The last event ID after this message (persists across messages, as in EventSource). */
  id: string;
  /** The event type; "message" when the stream gave none. */
  event: string;
  data: string;
}

export interface SseParserHandlers {
  onMessage: (message: SseMessage) => void;
  /** A valid `retry:` field: the reconnection delay in milliseconds. */
  onRetry?: (ms: number) => void;
}

const LINE_END = /\r\n|\r|\n/;

export class SseParser {
  private readonly handlers: SseParserHandlers;
  private buffer = '';
  private data: string[] = [];
  private eventType = '';
  private idBuffer = '';
  /** The previous chunk ended in CR: a LF that starts the next chunk completes that CRLF. */
  private skipLeadingLf = false;
  /** Set when a message is dispatched, as EventSource's last event ID string is. */
  lastEventId = '';

  constructor(handlers: SseParserHandlers) {
    this.handlers = handlers;
  }

  push(chunk: string): void {
    let text = chunk;
    if (this.skipLeadingLf && text.startsWith('\n')) text = text.slice(1);
    if (text !== '') this.skipLeadingLf = false;
    this.buffer += text;
    for (;;) {
      const match = LINE_END.exec(this.buffer);
      if (!match) return;
      const line = this.buffer.slice(0, match.index);
      this.buffer = this.buffer.slice(match.index + match[0].length);
      // A CR that ends the chunk ends the line now (no waiting for the next chunk), but it may be
      // the first half of a CRLF split across chunks.
      if (match[0] === '\r' && this.buffer === '') this.skipLeadingLf = true;
      this.line(line);
    }
  }

  private line(line: string): void {
    if (line === '') {
      this.dispatch();
      return;
    }
    if (line.startsWith(':')) return;
    const colon = line.indexOf(':');
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? '' : line.slice(colon + 1);
    if (value.startsWith(' ')) value = value.slice(1);

    switch (field) {
      case 'event':
        this.eventType = value;
        break;
      case 'data':
        this.data.push(value);
        break;
      case 'id':
        if (!value.includes('\0')) this.idBuffer = value;
        break;
      case 'retry':
        if (/^\d+$/.test(value)) this.handlers.onRetry?.(Number(value));
        break;
      default:
        break;
    }
  }

  private dispatch(): void {
    this.lastEventId = this.idBuffer;
    if (this.data.length === 0) {
      this.eventType = '';
      return;
    }
    const message: SseMessage = { id: this.lastEventId, event: this.eventType || 'message', data: this.data.join('\n') };
    this.data = [];
    this.eventType = '';
    this.handlers.onMessage(message);
  }
}
