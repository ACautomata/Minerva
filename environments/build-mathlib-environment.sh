#!/usr/bin/env bash
# Build the full Mathlib environment into the Lean toolchain prefix.
#
# Usage:
#   environments/build-mathlib-environment.sh [workspace]
#
# Environment:
#   MATHLIB_REF   Mathlib git tag to build (default: v4.36.0). It must match the
#                 Lean toolchain version and environments/mathlib.json's package
#                 version, otherwise Lake will try to fetch a different Lean.
#   MATHLIB_REPO  Repository to clone (default: leanprover-community/mathlib4).
#
# How the server discovers it: the compiled oleans are installed under
#   $(lean --print-prefix)/lib/lean/Mathlib
# which is the same LEAN_PATH entry the bare toolchain already uses. Point the
# server at environments/mathlib.json with MINERVA_ENVIRONMENT_MANIFEST; startup
# then probes the declared Mathlib module root there and derives environment_id
# from the toolchain version plus this package manifest.
set -euo pipefail

workspace="${1:-/opt/mathlib}"
mathlib_ref="${MATHLIB_REF:-v4.36.0}"
mathlib_repo="${MATHLIB_REPO:-https://github.com/leanprover-community/mathlib4.git}"
lean_prefix="$(lean --print-prefix)"
library="${lean_prefix}/lib/lean"

echo "Building Mathlib ${mathlib_ref} for $(lean --version)"

mkdir -p "${workspace}"
if [ ! -d "${workspace}/.git" ]; then
  git clone "${mathlib_repo}" "${workspace}"
fi

git -C "${workspace}" fetch --tags origin
git -C "${workspace}" checkout "${mathlib_ref}"

cd "${workspace}"
# Prebuilt oleans from Mathlib's cache; lake build fills any gaps (and verifies
# that every declared module actually compiled against this toolchain).
lake exe cache get
lake build

# Install the oleans beside the toolchain's own Init/Std/Lean oleans.
cp -a "${workspace}/.lake/build/lib/lean/." "${library}/"

# Fail the build if the installed environment cannot compile an import Mathlib
# snapshot against the same LEAN_PATH the server will use.
printf 'import Mathlib\n\n#check Nat\n' > "${workspace}/Smoke.lean"
LEAN_PATH="${library}" lean "${workspace}/Smoke.lean"

echo "Mathlib environment installed under ${library}"
