#!/bin/sh
# Host unit tests for hardware-independent firmware logic.
set -e
cd "$(dirname "$0")/../.."
out="${TMPDIR:-/tmp}/ks_test_product"
cc -std=c11 -Wall -Wextra -Werror -Iinclude src/app/product.c test/host/test_product.c -o "$out"
"$out"
