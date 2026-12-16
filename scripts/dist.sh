#!/bin/bash

set -e

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")"/.. && pwd)"
cd "$REPO_ROOT"

source "${REPO_ROOT}/scripts/_image_tag_base.sh"

green() {
    if [[ $2 == group ]]; then
        if [[ -n $GITHUB_ACTIONS ]]; then
            echo "::group::$1"
            return
        fi
    fi
    printf "\x1b[1;32m%s\x1b[m\n" "$1"
}

endgroup() {
    if [[ -n $GITHUB_ACTIONS ]]; then
        echo "::endgroup::"
    fi
}

do_inner() {
    local arch="$1"

    if [[ -n $RUYI_DIST_INNER_CONTAINERIZED ]]; then
        cd /home/b
        # shellcheck disable=SC1091
        . ./venv/bin/activate

        : "${RUYI_DIST_BUILD_DIR:?RUYI_DIST_BUILD_DIR is expected for containerized builds}"
        : "${POETRY_CACHE_DIR:?POETRY_CACHE_DIR is expected for containerized builds}"
        : "${CCACHE_DIR:?CCACHE_DIR is expected for containerized builds}"
        : "${RUYI_DIST_CACHE_DIR:?RUYI_DIST_CACHE_DIR is expected for containerized builds}"
    else
        # we're running in the host environment
        # give defaults for the directories
        local tmp_prefix="$REPO_ROOT/tmp"
        : "${CCACHE_DIR:=$tmp_prefix/ccache.$arch}"
        : "${POETRY_CACHE_DIR:=$tmp_prefix/poetry-cache.$arch}"
        : "${RUYI_DIST_BUILD_DIR:=$tmp_prefix/build.$arch}"
        : "${RUYI_DIST_CACHE_DIR:=$tmp_prefix/ruyi-dist-cache.$arch}"
        export CCACHE_DIR POETRY_CACHE_DIR RUYI_DIST_BUILD_DIR RUYI_DIST_CACHE_DIR
    fi
    mkdir -p "$RUYI_DIST_BUILD_DIR" "$POETRY_CACHE_DIR" "$CCACHE_DIR" "$RUYI_DIST_CACHE_DIR"

    : "${VIRTUAL_ENV:?you must build in a Python virtual environment}"

    : "${MAKEFLAGS:=-j$(nproc)}"
    export MAKEFLAGS

    if [[ -n $CI ]]; then
        green "current user info" group
        id
        endgroup
        green "home directory contents" group
        echo "pwd: $(pwd)"
        ls -alF .
        endgroup
        green "repo contents" group
        echo "REPO_ROOT: $REPO_ROOT"
        ls -alF "$REPO_ROOT"
        endgroup
        green "ruyi-dist-cache contents" group
        ls -alF "$RUYI_DIST_CACHE_DIR"
        endgroup

        if [[ ! -O $REPO_ROOT ]]; then
            green "adding the repo to the list of Git safe directories"
            git config --global --add safe.directory "$REPO_ROOT"
        fi
    fi

    [[ -n $RUYI_DIST_INNER_CONTAINERIZED ]] && cd "$REPO_ROOT"

    # avoid long build times if a prebuilt cache of artifacts is available
    local _has_binaries_ready=false
    case "$arch" in
    riscv64)
        if [[ -n $RUYI_DIST_RISCV64_WHEELS_INDEXES ]]; then
            # It's impossible within Poetry's resolution model to simultaneously
            # attain the following:
            #
            # 1. One poetry.lock fits all architectures
            # 2. PyPI artifacts are preferred
            # 3. Fallback to RISE (or our own mirror) without kicking out PyPI
            # 4. No self-deployed aggregating index necessary
            #
            # With 1 and 2, 3 is impossible without sacrificing 4. That's
            # because some packages are just lacking riscv64 wheels on PyPI,
            # while RISE or our own mirror provides *only* riscv64 wheels.
            # Poetry only resolves at *package* level, not individual wheels,
            # so that means for such a dependency, it's either all-PyPI and
            # no RISC-V, or *RISC-V but no other architectures, not even sdists*,
            # unless an PyPI-protocol-aware proxy is used that can merge
            # the wheels before presenting the unified picture to Poetry.
            # That's a lot of maintenance burden so out of reach.
            #
            # Previously, 1 was sacrificed, by making only the riscv64 dist
            # patch the pyproject.toml on the fly and regenerate the lock to
            # pull in supplemental wheels from our own mirror. This makes the
            # Git repository dirty after a riscv64 build. Maintaining that
            # mirror was also a lot of manual work which is best spent elsewhere.
            #
            # Now that RISE provides prebuilt riscv64 wheels for most packages,
            # the RISE registry and the ISCAS mirror are treated as trusted
            # distribution sources for the riscv64 wheels, alongside PyPI and
            # the builder image. Index compromise is accepted under the current
            # build threat model; verifying wheel provenance would require an
            # independently maintained hash or signature allowlist. Let's work
            # around Poetry and just install required packages with pip.
            read -ra _extra_indexes <<< "$RUYI_DIST_RISCV64_WHEELS_INDEXES"

            green "pre-installing binary wheels from extra index(es)" group

            local _preinstall_pkgs=( cffi lz4 pyyaml zstandard )
            local _locked_requirements
            _locked_requirements="$(
                poetry run python - "${_preinstall_pkgs[@]}" <<'EOF'
import sys
import tomllib
from pathlib import Path

wanted = set(sys.argv[1:])
lock = tomllib.loads(Path("poetry.lock").read_text(encoding="utf-8"))
versions = {
    package["name"].lower(): package["version"]
    for package in lock["package"]
    if package["name"].lower() in wanted
}
print(" ".join(f"{name}=={versions[name]}" for name in sys.argv[1:]))
EOF
            )"
            local _preinstall_reqs=()
            read -r -a _preinstall_reqs <<< "$_locked_requirements"

            local _preinstall_args=()
            for idx in "${_extra_indexes[@]}"; do
                _preinstall_args+=( --extra-index-url "$idx" )
            done
            _preinstall_args+=(
                --prefer-binary
                # Let Poetry install the locked dependency set afterwards.
                --no-deps
                "${_preinstall_reqs[@]}"
            )

            # Workaround: The ISCAS mirror may respond with an invalid
            # "Content-Type: text/html; charset=utf-8,gbk" header, which makes
            # pip fail to decode its simple index pages. Register the
            # normalized codec name as an alias of UTF-8 for the pip invocation.
            local _pip_compat_dir="$RUYI_DIST_BUILD_DIR/pip-compat"
            mkdir -p "$_pip_compat_dir"
            cat > "$_pip_compat_dir/sitecustomize.py" <<'EOF'
import codecs


def _register_compat_codecs():
    def search_function(encoding_name):
        normalized = "".join(
            char if char.isalnum() else "_" for char in encoding_name.lower()
        )
        if normalized == "utf_8_gbk":
            return codecs.lookup("utf-8")
        return None

    codecs.register(search_function)


_register_compat_codecs()
EOF
            PYTHONPATH="${_pip_compat_dir}${PYTHONPATH:+:$PYTHONPATH}" \
                poetry run pip install "${_preinstall_args[@]}"
            endgroup
            _has_binaries_ready=true
            unset idx _preinstall_args _preinstall_pkgs _preinstall_reqs \
                _locked_requirements _extra_indexes _pip_compat_dir
        fi
    esac

    # build dep(s) with extension(s) if no prebuilt artifact is available on PyPI
    # for now this is / these are:
    #
    # - n/a
    #
    # the scaffolding is kept as a reference should any need arise later
    case "$arch" in
    amd64|arm64) ;;
    *)
        "$_has_binaries_ready" || true
        ;;
    esac

    green "installing deps" group
    poetry install --with=dist --without=dev
    endgroup

    if [[ -d ${REPO_ROOT}/scripts/patches/nuitka ]]; then
        green "patching Nuitka" group
        pushd "$VIRTUAL_ENV"/lib/python*/site-packages > /dev/null
        for patch_file in "$REPO_ROOT"/scripts/patches/nuitka/*.patch; do
            echo "    * $(basename "$patch_file")"
            patch -Np1 < "$patch_file"
        done
        popd > /dev/null
        endgroup
    fi

    exec ./scripts/dist-inner.py
}

do_docker_build() {
    local arch="$1"
    local goarch="${RUYI_DIST_GOARCH:-$arch}"

    local CCACHE_DIR="$REPO_ROOT/tmp/ccache.${arch}"
    local POETRY_CACHE_DIR="$REPO_ROOT/tmp/poetry-cache.${arch}"
    local RUYI_DIST_BUILD_DIR="$REPO_ROOT/tmp/build.${arch}"
    local RUYI_DIST_CACHE_DIR="$REPO_ROOT/tmp/ruyi-dist-cache.${arch}"
    mkdir -p "$CCACHE_DIR" "$POETRY_CACHE_DIR" "$RUYI_DIST_BUILD_DIR" "$RUYI_DIST_CACHE_DIR"

    docker_args=(
        --rm
        -i  # required to be able to interrupt the build with ^C
        --platform "linux/${goarch}"
        -v "$REPO_ROOT":/home/b/ruyi
        -v "$CCACHE_DIR":/ccache
        -v "$POETRY_CACHE_DIR":/poetry-cache
        -v "$RUYI_DIST_BUILD_DIR":/build
        -v "$RUYI_DIST_CACHE_DIR":/ruyi-dist-cache
        -e RUYI_DIST_INNER=x
        -e RUYI_DIST_INNER_CONTAINERIZED=x
        -e CCACHE_DIR=/ccache
        -e POETRY_CACHE_DIR=/poetry-cache
        -e RUYI_DIST_BUILD_DIR=/build
        -e RUYI_DIST_CACHE_DIR=/ruyi-dist-cache
    )

    if [[ -n $RUYI_DIST_RISCV64_WHEELS_INDEXES ]]; then
        docker_args+=(
            -e RUYI_DIST_RISCV64_WHEELS_INDEXES="${RUYI_DIST_RISCV64_WHEELS_INDEXES}"
        )
    fi

    # only allocate pty if currently running interactively
    # check if stdout is a tty
    if [[ -t 1 ]]; then
        docker_args+=( -t )
    fi

    docker_args+=(
        "$(image_tag_base "$arch")"
        /home/b/ruyi/scripts/dist.sh "$arch"
    )

    exec docker run "${docker_args[@]}"
}

main() {
    if [[ -n $RUYI_DIST_INNER ]]; then
        do_inner "$@"
    fi

    local host_arch="$1"
    local build_arch
    local build_arch_is_officially_supported=false

    build_arch="$(convert_uname_arch_to_ruyi "$(uname -m)")"
    if is_docker_dist_build_supported "$build_arch"; then
        build_arch_is_officially_supported=true
    fi

    if [[ -z $host_arch ]]; then
        host_arch="$build_arch"
        echo "usage: $0 [arch]" >&2
        echo "info: defaulting to build machine arch $build_arch" >&2
    fi

    if is_docker_dist_build_supported "$host_arch"; then
        do_docker_build "$host_arch"
    else
        echo "warning: Docker-based dist builds for architecture $host_arch is not supported" >&2
        if [[ -n "$RUYI_DIST_FORCE_IMAGE_TAG" ]]; then
            # but this is explicitly requested so...
            do_docker_build "$host_arch"
        else
            # Because of the way Nuitka works, cross builds cannot be supported.
            #
            # But without knowledge of the Debian name for the user's arch, we
            # cannot know whether the user is actually doing native builds on
            # their arch, with $build_arch expected to differ from `uname -m`
            # output.
            #
            # On the other hand, if the build arch is supported, when
            # $host_arch differs from $build_arch we can indeed be sure that
            # the build will fail.
            if [[ $build_arch != "$host_arch" ]]; then
                if "$build_arch_is_officially_supported"; then
                    echo "error: cross building is not possible with Nuitka" >&2
                    echo "info: to our knowledge, $host_arch is not the same as $build_arch" >&2
                    echo "info: please retry with $host_arch hardware / emulation / sysroot instead" >&2
                    exit 1
                fi

                echo "warning: the requested arch $host_arch differs from the build machine arch $build_arch, but the build is not Docker-based" >&2
                echo "warning: cross builds are not supported and will fail" >&2
            fi

            echo "warning: your build may not be reproducible" >&2
            do_inner "$@"
        fi
    fi
}

main "$@"
