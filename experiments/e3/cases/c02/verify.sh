#!/usr/bin/env bash
# c02, one look at the app: exit 0 healthy, 10 not, 2 when it could not be read. The same as the strict check.
exec bash "$(cd "$(dirname "$0")" && pwd)/remediate/check.sh"
