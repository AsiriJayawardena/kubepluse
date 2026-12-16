package logtpl

import (
	"bytes"
	"errors"
)

// errNotCRI marks a line that is not in the CRI log format.
var errNotCRI = errors.New("not a CRI log line")

// criLine is one parsed CRI log line: "<RFC3339Nano timestamp> <stdout|stderr> <P|F>[:tag] <message>".
type criLine struct {
	partial bool   // the tag starts with "P": the message continues on the next line
	message []byte // aliases the input
}

// parseCRI parses one line without its newline. The timestamp is only shape-checked; mining
// never uses it.
func parseCRI(line []byte) (criLine, error) {
	line = bytes.TrimSuffix(line, []byte{'\r'})
	ts, rest, ok := bytes.Cut(line, []byte{' '})
	if !ok || len(ts) < 20 || ts[4] != '-' || ts[10] != 'T' {
		return criLine{}, errNotCRI
	}
	stream, rest, ok := bytes.Cut(rest, []byte{' '})
	if !ok || (!bytes.Equal(stream, []byte("stdout")) && !bytes.Equal(stream, []byte("stderr"))) {
		return criLine{}, errNotCRI
	}
	tag, msg, _ := bytes.Cut(rest, []byte{' '}) // an empty message may have no trailing space
	if len(tag) == 0 || (tag[0] != 'P' && tag[0] != 'F') {
		return criLine{}, errNotCRI
	}
	return criLine{partial: tag[0] == 'P', message: msg}, nil
}
