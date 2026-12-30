#!/usr/bin/env bash
# c25, one look at the names: exit 0 all are found, 10 one is not, 2 when it could not be asked. The same as the
# strict check.
exec bash "$(cd "$(dirname "$0")" && pwd)/remediate/check.sh"
