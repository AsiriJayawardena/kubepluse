#!/usr/bin/env bash
# c08, one look at the app's profile: exit 0 as wanted, 10 not, 2 when it could not be read. The same as the strict check.
exec bash "$(cd "$(dirname "$0")" && pwd)/remediate/check.sh"
