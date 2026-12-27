#!/bin/sh
# Builds Ramulator 2.1 as a shared library with g++ only.
#   sh tb/build_ramulator.sh ARCHIVE_DIR [OUTPUT_DIR]
# ARCHIVE_DIR holds the three source archives listed below, downloaded from
# codeload.github.com. Python bindings are not needed.
set -eu
archives=$(cd "$1" && pwd)
out=${2:-$HOME/.cache/mneme-loom-ramulator}
commit=7bead6cb7c4b03e095c6d4769ae3181a8e0bf6da
mkdir -p "$out"
cd "$out"
sha256sum -c <<EOF
15c9c3f0c2e1eb3695f3c3dcec71cac9ee4d9b1faf892356622707a179886b59  $archives/ramulator2-$commit.tar.gz
1250e4cc58bf06ee631567523f48848dc4596133e163f02615c97f78bab6c811  $archives/fmt-10.2.1.tar.gz
25cb043240f828a8c51beb830569634bc7ac603978e0f69d6b63558dadefd49a  $archives/yaml-cpp-0.9.0.tar.gz
EOF
unpack() {
    rm -rf -- "$2"
    mkdir "$2"
    tar xzf "$archives/$1" -C "$2" --strip-components=1
}
unpack "ramulator2-$commit.tar.gz" source
unpack fmt-10.2.1.tar.gz fmt
unpack yaml-cpp-0.9.0.tar.gz yaml-cpp
rm -rf -- obj
mkdir obj
{ find source/src/ramulator -name '*.cpp' ! -path '*/python/*'
  echo fmt/src/format.cc
  find yaml-cpp/src -maxdepth 1 -name '*.cpp'; } |
    xargs -P "$(nproc)" -I{} sh -c '
        g++ -std=c++20 -O3 -DNDEBUG -fPIC -Isource/src -Ifmt/include -Iyaml-cpp/include \
            -c "$1" -o "obj/$(echo "$1" | tr / _).o"' _ {}
g++ -shared -o libramulator.so obj/*.o
echo "Built $out/libramulator.so"