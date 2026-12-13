package facts

import (
	"errors"
	"strings"
)

// Errors from shlexSplit, matching Python's shlex.
var (
	errNoClosingQuote = errors.New("no closing quotation")
	errNoEscapedChar  = errors.New("no escaped character")
)

// shlexSplit splits s like Python's shlex.split(s) (POSIX mode, no comments), which the testbed
// collector uses on kubelet environment files: whitespace is space, tab, CR and LF; single
// quotes keep everything; inside double quotes a backslash escapes only `"` and `\`; outside
// quotes a backslash escapes any character; an empty quoted string is a token.
func shlexSplit(s string) ([]string, error) {
	const (
		stWhite = iota
		stWord
		stSingle
		stDouble
		stEscape
	)
	isWhite := func(r rune) bool { return r == ' ' || r == '\t' || r == '\r' || r == '\n' }

	var (
		out     []string
		tok     strings.Builder
		quoted  bool
		state   = stWhite
		escFrom = stWord // the state a backslash returns to
	)
	emit := func() {
		if tok.Len() > 0 || quoted {
			out = append(out, tok.String())
		}
		tok.Reset()
		quoted = false
	}
	for _, r := range s {
		switch state {
		case stWhite, stWord:
			switch {
			case isWhite(r):
				if state == stWord {
					emit()
				}
				state = stWhite
			case r == '\\':
				escFrom, state = stWord, stEscape
			case r == '\'':
				state = stSingle
			case r == '"':
				state = stDouble
			default:
				tok.WriteRune(r)
				state = stWord
			}
		case stSingle:
			quoted = true
			if r == '\'' {
				state = stWord
			} else {
				tok.WriteRune(r)
			}
		case stDouble:
			quoted = true
			switch r {
			case '"':
				state = stWord
			case '\\':
				escFrom, state = stDouble, stEscape
			default:
				tok.WriteRune(r)
			}
		case stEscape:
			// Inside double quotes, a backslash before anything but `"` or `\` is kept.
			if escFrom == stDouble && r != '"' && r != '\\' {
				tok.WriteByte('\\')
			}
			tok.WriteRune(r)
			state = escFrom
		}
	}
	switch state {
	case stSingle, stDouble:
		return nil, errNoClosingQuote
	case stEscape:
		return nil, errNoEscapedChar
	case stWord:
		emit()
	}
	return out, nil
}
