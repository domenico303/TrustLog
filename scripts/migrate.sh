#!/bin/sh
set -eu

psql -v ON_ERROR_STOP=1 --single-transaction \
  -U trustlog -d trustlog \
  -f /migrations/001_test_acquisition.sql