"""Integration hook execution and snapshot construction."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
import hashlib
import pathlib
from typing import TYPE_CHECKING, cast

from ...config import DEFAULT_APP_NAME, GlobalConfig
from ...utils.xdg_basedir import XDGBaseDir
from ..host import get_native_host
from ..state import PackageInstallationInfo
from .model import (
    FileRepresentation,
    InstallationIdentity,
    IntegrationCtx,
    IntegrationHook,
    IntegrationParams,
    IntegrationSnapshot,
    ManagedFile,
    ManagedFileSpec,
    PackageInfo,
    PackageKey,
    SnapshotFile,
    SourceHandle,
    SymlinkRepresentation,
)
from .resource_id import resource_id as encode_resource_id
from .sources import resolve_source as resolve_package_source
from .state import IntegrationStateStore, snapshot_id_for
from .sync import sync_managed_files
from .templates import make_base_context

if TYPE_CHECKING:
    from ...pluginhost.ctx import PluginHostContext
    from ...pluginhost.traits import SupportsEvalFunction, SupportsGetOption
    from ..composite_repo import CompositeRepo
    from ..pkg_manifest import BoundPackageManifest
    from ..repo import MetadataRepo

if TYPE_CHECKING:
    from semver.version import Version
else:
    try:
        from semver.version import Version  # type: ignore[import-untyped,unused-ignore]
    except ModuleNotFoundError:
        from semver import VersionInfo as Version  # type: ignore[import-untyped,unused-ignore]


_ALLOWED_BASES = frozenset({"data_home"})


def is_integration_eligible_host(host: str) -> bool:
    """Whether ``host`` may contribute to native-host integrations.

    Blob packages are host-independent and recorded with an empty host.
    """
    host_str = str(host)
    return host_str == "" or host_str == str(get_native_host())


def _version_is_newer_or_equal(candidate: str, current: str) -> bool:
    try:
        return Version.parse(candidate) >= Version.parse(current)
    except ValueError:
        return candidate >= current


def installation_key_for_parts(
    repo_id: str,
    category: str,
    name: str,
    version: str,
    host: str,
) -> str:
    key = f"{repo_id}:{category}/{name} {version}"
    if host:
        key += f" host={host}"
    return key


def snapshot_id_for_package(
    repo_id: str,
    category: str,
    name: str,
    version: str,
    host: str,
) -> str:
    return snapshot_id_for(
        installation_key_for_parts(
            repo_id,
            category,
            name,
            version,
            host,
        )
    )


def _installation_identity(
    info: PackageInstallationInfo,
) -> InstallationIdentity:
    return InstallationIdentity(
        category=info.category,
        name=info.name,
        version=info.version,
        host=info.host,
    )


def snapshot_id_for_installation(info: PackageInstallationInfo) -> str:
    return snapshot_id_for_package(
        info.repo_id,
        info.category,
        info.name,
        info.version,
        info.host,
    )


def active_installations(
    config: GlobalConfig,
    host: str,
    *,
    exclude: InstallationIdentity | None = None,
) -> list[PackageInstallationInfo]:
    host_str = str(host)
    if is_integration_eligible_host(host_str):
        eligible_hosts = {"", str(get_native_host())}
    else:
        eligible_hosts = {host_str}

    active: dict[PackageKey, PackageInstallationInfo] = {}
    for info in config.ruyipkg_global_state.list_installed_packages():
        if info.host not in eligible_hosts:
            continue
        if exclude is not None and _installation_identity(info) == exclude:
            continue
        key = PackageKey(info.category, info.name)
        previous = active.get(key)
        if previous is None or _version_is_newer_or_equal(
            info.version,
            previous.version,
        ):
            active[key] = info
    return list(active.values())


def desired_managed_files(
    config: GlobalConfig,
    store: IntegrationStateStore,
    host: str,
    *,
    exclude: InstallationIdentity | None = None,
    data_home: pathlib.Path | None = None,
) -> dict[pathlib.Path, SnapshotFile]:
    if data_home is None:
        data_home = XDGBaseDir(DEFAULT_APP_NAME).data_home
    desired: dict[pathlib.Path, SnapshotFile] = {}
    for info in active_installations(config, host, exclude=exclude):
        snapshot = store.load_snapshot(snapshot_id_for_installation(info))
        if snapshot is None:
            continue
        for entry in snapshot.files:
            if entry.base != "data_home":
                raise ValueError(f"unsupported integration base: {entry.base!r}")
            desired[data_home / entry.relative_path] = entry
    return desired


def _validate_base(base: object) -> str:
    if not isinstance(base, str) or base not in _ALLOWED_BASES:
        raise ValueError(f"unknown integration destination base: {base!r}")
    return base


def _normalize_relative_path(raw_path: object, *, what: str) -> str:
    if not isinstance(raw_path, str):
        raise ValueError(f"{what} must be a string")
    if not raw_path:
        raise ValueError(f"{what} must not be empty")
    if "\x00" in raw_path:
        raise ValueError(f"{what} must not contain NUL bytes")

    path = pathlib.Path(raw_path)
    if path.is_absolute():
        raise ValueError(f"{what} must be relative: {raw_path!r}")
    if ".." in path.parts:
        raise ValueError(f"{what} must not contain parent traversal: {raw_path!r}")

    normalized = path.as_posix()
    if normalized in ("", "."):
        raise ValueError(f"{what} must not be empty")
    return normalized


def _normalize_file_content(content: object) -> bytes:
    if isinstance(content, str):
        return content.encode("utf-8")
    if isinstance(content, bytes):
        return content
    raise ValueError("integration file content must be str or bytes")


def _validate_executable(executable: object) -> bool:
    if not isinstance(executable, bool):
        raise ValueError("integration file executable flag must be a boolean")
    return executable


def _validate_symlink_target(
    data_home: pathlib.Path,
    relative_path: str,
    target: object,
) -> str:
    if not isinstance(target, str):
        raise ValueError("symlink target must be a string")
    if not target:
        raise ValueError("symlink target must not be empty")
    if "\x00" in target:
        raise ValueError("symlink target must not contain NUL bytes")

    base_root = pathlib.Path(data_home).resolve(strict=False)
    destination_parent = (base_root / relative_path).parent
    target_path = pathlib.Path(target)
    if target_path.is_absolute():
        resolved = target_path.resolve(strict=False)
    else:
        resolved = (destination_parent / target_path).resolve(strict=False)

    if not resolved.is_relative_to(base_root):
        raise ValueError(f"symlink target escapes its base: {target!r}")
    return target


class IntegrationContext:
    """Concrete invocation context handed to an integration plugin."""

    def __init__(
        self,
        hook: IntegrationHook,
        package: PackageInfo,
        commands: Mapping[str, str],
        *,
        repo_root: pathlib.Path,
        install_root: pathlib.Path,
        data_home: pathlib.Path,
    ) -> None:
        self.hook = hook
        self.hook_id = hook.hook_id
        self.plugin_id = f"ruyi-integration-{hook.kind}"
        self.kind = hook.kind
        self.params: IntegrationParams = dict(hook.params)
        self.package = package
        self.commands: Mapping[str, str] = dict(commands)
        self._repo_root = pathlib.Path(repo_root)
        self._install_root = pathlib.Path(install_root)
        self._data_home = pathlib.Path(data_home)
        self._resolved_source_paths: list[str] = []

    @property
    def resolved_source_paths(self) -> tuple[str, ...]:
        return tuple(self._resolved_source_paths)

    def resolve_source(
        self,
        path_or_paths: str | list[str],
    ) -> SourceHandle:
        handle = resolve_package_source(
            self._repo_root,
            self.package.category,
            self.package.name,
            self._install_root,
            path_or_paths,
        )
        if handle.relative_path not in self._resolved_source_paths:
            self._resolved_source_paths.append(handle.relative_path)
        return handle

    def resource_id(self, name: str) -> str:
        return encode_resource_id(
            self.package.category,
            self.package.name,
            self.hook_id,
            name,
        )

    def file(
        self,
        base: str,
        relative_path: str,
        content: str | bytes,
        executable: bool = False,
    ) -> ManagedFile:
        validated_base = _validate_base(base)
        normalized_path = _normalize_relative_path(
            relative_path,
            what="integration output path",
        )
        data = _normalize_file_content(content)
        executable_flag = _validate_executable(executable)
        return ManagedFileSpec(
            hook_id=self.hook_id,
            kind=self.kind,
            logical_key=normalized_path,
            base=validated_base,
            relative_path=normalized_path,
            representation=FileRepresentation(
                content=data,
                executable=executable_flag,
            ),
        )

    def symlink(
        self,
        base: str,
        relative_path: str,
        target: str,
    ) -> ManagedFile:
        validated_base = _validate_base(base)
        normalized_path = _normalize_relative_path(
            relative_path,
            what="integration output path",
        )
        validated_target = _validate_symlink_target(
            self._data_home,
            normalized_path,
            target,
        )
        return ManagedFileSpec(
            hook_id=self.hook_id,
            kind=self.kind,
            logical_key=normalized_path,
            base=validated_base,
            relative_path=normalized_path,
            representation=SymlinkRepresentation(target=validated_target),
        )


@dataclass(frozen=True)
class _HookOutputs:
    files: list[SnapshotFile]
    blobs: dict[str, bytes]


class IntegrationService:
    """Execute integration hooks and manage integration snapshots."""

    def __init__(self, config: GlobalConfig, repo: "CompositeRepo") -> None:
        self._config = config
        self._repo = repo
        self._dirs = XDGBaseDir(DEFAULT_APP_NAME)
        self._state_store: IntegrationStateStore | None = None
        self._phctxs: dict[
            str,
            PluginHostContext[SupportsGetOption, SupportsEvalFunction],
        ] = {}
        self._pending_blobs: dict[str, bytes] = {}

    @property
    def state_store(self) -> IntegrationStateStore:
        if self._state_store is None:
            self._state_store = IntegrationStateStore(
                pathlib.Path(self._config.ruyipkg_state_root)
            )
        return self._state_store

    @property
    def data_home(self) -> pathlib.Path:
        return self._dirs.data_home

    def active_installations(
        self,
        host: str,
        *,
        exclude: InstallationIdentity | None = None,
    ) -> list[PackageInstallationInfo]:
        return active_installations(self._config, host, exclude=exclude)

    def desired_managed_files(
        self,
        host: str,
        *,
        exclude: InstallationIdentity | None = None,
    ) -> dict[pathlib.Path, SnapshotFile]:
        return desired_managed_files(
            self._config,
            self.state_store,
            host,
            exclude=exclude,
            data_home=self._dirs.data_home,
        )

    def sync_desired_files(
        self,
        host: str,
        *,
        exclude: InstallationIdentity | None = None,
    ) -> None:
        desired = self.desired_managed_files(host, exclude=exclude)
        sync_managed_files(
            desired,
            self.state_store,
            {},
            self._dirs.data_home,
        )

    def _metadata_repo_for(
        self,
        pm: "BoundPackageManifest",
    ) -> "MetadataRepo":
        for candidate in self._repo.iter_repos():
            if candidate.repo_id == pm.repo_id:
                return candidate
        return pm.repo

    def _get_phctx(
        self,
        metadata_repo: "MetadataRepo",
    ) -> "PluginHostContext[SupportsGetOption, SupportsEvalFunction]":
        key = str(metadata_repo.root)
        cached = self._phctxs.get(key)
        if cached is not None:
            return cached

        from ...pluginhost.ctx import PluginHostContext

        phctx = PluginHostContext.new(
            self._config.logger,
            pathlib.Path(metadata_repo.plugin_root),
            locale=self._config.lang_code,
            message_store_factory=lambda: metadata_repo.messages,
        )
        self._phctxs[key] = phctx
        return phctx

    def _load_entrypoint(
        self,
        metadata_repo: "MetadataRepo",
        kind: str,
    ) -> Callable[
        [IntegrationCtx, Mapping[str, object]],
        Sequence[ManagedFileSpec],
    ]:
        from ...pluginhost.integrations import load_integration_entrypoint

        return load_integration_entrypoint(
            self._get_phctx(metadata_repo),
            kind,
        )

    def _resolve_commands(
        self,
        pm: "BoundPackageManifest",
        install_root: pathlib.Path,
        host: str,
    ) -> dict[str, str]:
        binary_metadata = pm.binary_metadata
        if binary_metadata is None:
            return {}

        raw_commands = binary_metadata.get_commands_for_host(host)
        root = install_root.resolve(strict=False)
        commands: dict[str, str] = {}
        for name, raw_path in raw_commands.items():
            if not name:
                raise ValueError("package command name must be non-empty")
            normalized = _normalize_relative_path(
                raw_path,
                what=f"command path for {name!r}",
            )
            resolved = (root / normalized).resolve(strict=False)
            if not resolved.is_relative_to(root):
                raise ValueError(
                    f"package command {name!r} escapes package root: {raw_path!r}"
                )
            commands[name] = str(resolved)
        return commands

    @staticmethod
    def _hook_error_message(
        pm: "BoundPackageManifest",
        hook: IntegrationHook,
        exc: BaseException,
        source_paths: Sequence[str] = (),
    ) -> str:
        message = (
            f"integration hook {hook.hook_id!r} of package "
            f"{pm.category}/{pm.name} {pm.ver} (kind {hook.kind!r}) failed"
        )
        if source_paths:
            joined = ", ".join(repr(path) for path in source_paths)
            message += f" while processing source {joined}"
        return f"{message}: {exc}"

    def _normalize_hook_outputs(
        self,
        hook: IntegrationHook,
        outputs: object,
        data_home: pathlib.Path,
    ) -> "_HookOutputs":
        if outputs is None or isinstance(outputs, (str, bytes, bytearray)):
            raise ValueError(
                "integration entrypoint must return a sequence of managed files"
            )
        try:
            specs = list(cast(Sequence[object], outputs))
        except TypeError as exc:
            raise ValueError(
                "integration entrypoint must return a sequence of managed files"
            ) from exc

        files: list[SnapshotFile] = []
        pending_blobs: dict[str, bytes] = {}
        seen_logical_keys: set[str] = set()

        for index, spec in enumerate(specs):
            if not isinstance(spec, ManagedFileSpec):
                raise ValueError(
                    f"managed file entry {index} has invalid type {type(spec).__name__}"
                )
            if spec.hook_id != hook.hook_id:
                raise ValueError(
                    f"managed file entry {index} belongs to hook "
                    f"{spec.hook_id!r}, expected {hook.hook_id!r}"
                )
            if spec.kind != hook.kind:
                raise ValueError(
                    f"managed file entry {index} belongs to kind "
                    f"{spec.kind!r}, expected {hook.kind!r}"
                )

            base = _validate_base(spec.base)
            relative_path = _normalize_relative_path(
                spec.relative_path,
                what="integration output path",
            )
            logical_key = _normalize_relative_path(
                spec.logical_key,
                what="integration output logical key",
            )
            if logical_key in seen_logical_keys:
                raise ValueError(f"duplicate managed file logical key: {logical_key!r}")
            seen_logical_keys.add(logical_key)

            representation = spec.representation
            if isinstance(representation, FileRepresentation):
                content = _normalize_file_content(representation.content)
                executable = _validate_executable(representation.executable)
                digest = hashlib.sha256(content).hexdigest()
                pending_blobs[digest] = content
                files.append(
                    SnapshotFile(
                        hook_id=spec.hook_id,
                        kind=spec.kind,
                        logical_key=logical_key,
                        base=base,
                        relative_path=relative_path,
                        representation="file",
                        hash=digest,
                        executable=executable,
                        target=None,
                    )
                )
            elif isinstance(representation, SymlinkRepresentation):
                target = _validate_symlink_target(
                    data_home,
                    relative_path,
                    representation.target,
                )
                digest = hashlib.sha256(target.encode("utf-8")).hexdigest()
                files.append(
                    SnapshotFile(
                        hook_id=spec.hook_id,
                        kind=spec.kind,
                        logical_key=logical_key,
                        base=base,
                        relative_path=relative_path,
                        representation="symlink",
                        hash=digest,
                        executable=False,
                        target=target,
                    )
                )
            else:
                raise ValueError(
                    f"managed file entry {index} has unsupported representation: "
                    f"{type(representation).__name__}"
                )

        return _HookOutputs(files=files, blobs=pending_blobs)

    def _run_hook(
        self,
        pm: "BoundPackageManifest",
        metadata_repo: "MetadataRepo",
        hook: IntegrationHook,
        package: PackageInfo,
        commands: Mapping[str, str],
        base_context: Mapping[str, object],
        install_root: pathlib.Path,
        data_home: pathlib.Path,
    ) -> "_HookOutputs":
        ctx = IntegrationContext(
            hook=hook,
            package=package,
            commands=commands,
            repo_root=pathlib.Path(metadata_repo.root),
            install_root=install_root,
            data_home=data_home,
        )
        try:
            entrypoint = self._load_entrypoint(metadata_repo, hook.kind)
            outputs: object = entrypoint(ctx, base_context)
            return self._normalize_hook_outputs(hook, outputs, data_home)
        except FileNotFoundError as exc:
            raise FileNotFoundError(
                self._hook_error_message(
                    pm,
                    hook,
                    exc,
                    ctx.resolved_source_paths,
                )
            ) from exc
        except ValueError as exc:
            raise ValueError(
                self._hook_error_message(
                    pm,
                    hook,
                    exc,
                    ctx.resolved_source_paths,
                )
            ) from exc
        except Exception as exc:
            raise RuntimeError(
                self._hook_error_message(
                    pm,
                    hook,
                    exc,
                    ctx.resolved_source_paths,
                )
            ) from exc

    def build_snapshot(
        self,
        pm: "BoundPackageManifest",
        install_root: str | pathlib.Path,
        host: str,
    ) -> IntegrationSnapshot:
        host_str = str(host)
        install_root_path = pathlib.Path(install_root)
        package = PackageInfo(
            category=pm.category,
            name=pm.name,
            version=pm.ver,
            host=host_str,
            root=str(install_root_path),
        )
        commands = self._resolve_commands(pm, install_root_path, host_str)
        base_context = make_base_context(package, commands)
        metadata_repo = self._metadata_repo_for(pm)
        data_home = self._dirs.data_home

        files: list[SnapshotFile] = []
        pending_blobs: dict[str, bytes] = {}
        for hook in sorted(pm.integration_hooks, key=lambda item: item.hook_id):
            hook_outputs = self._run_hook(
                pm,
                metadata_repo,
                hook,
                package,
                commands,
                base_context,
                install_root_path,
                data_home,
            )
            files.extend(hook_outputs.files)
            pending_blobs.update(hook_outputs.blobs)

        files.sort(
            key=lambda entry: (
                entry.hook_id,
                entry.kind,
                entry.logical_key,
                entry.relative_path,
            )
        )
        self._pending_blobs.update(pending_blobs)
        return IntegrationSnapshot(
            snapshot_id=snapshot_id_for_package(
                pm.repo_id,
                pm.category,
                pm.name,
                pm.ver,
                host_str,
            ),
            repo_id=pm.repo_id,
            category=pm.category,
            name=pm.name,
            version=pm.ver,
            host=host_str,
            files=tuple(files),
        )

    def publish_snapshot(self, snapshot: IntegrationSnapshot) -> None:
        store = self.state_store
        for entry in snapshot.files:
            if entry.representation != "file":
                continue
            content = self._pending_blobs.get(entry.hash)
            if content is None:
                try:
                    store.load_blob(entry.hash)
                    continue
                except (OSError, ValueError) as exc:
                    raise ValueError(
                        f"missing content for snapshot file "
                        f"{entry.logical_key!r} ({entry.hash})"
                    ) from exc
            digest = store.save_blob(content)
            if digest != entry.hash:
                raise ValueError(
                    f"snapshot file {entry.logical_key!r} hash mismatch: "
                    f"expected {entry.hash}, got {digest}"
                )
        store.save_snapshot(snapshot)

    def resync_package(
        self,
        pm: "BoundPackageManifest",
        install_root: str | pathlib.Path,
        host: str,
    ) -> None:
        host_str = str(host)
        if not is_integration_eligible_host(host_str):
            return
        install_root_path = pathlib.Path(install_root)
        info = self._config.ruyipkg_global_state.get_installation(
            pm.repo_id,
            pm.category,
            pm.name,
            pm.ver,
            host_str,
        )
        if info is None:
            raise FileNotFoundError(
                f"package {pm.category}/{pm.name} {pm.ver} is not installed"
            )
        if not install_root_path.is_dir():
            raise FileNotFoundError(
                f"installed package root does not exist: {install_root_path}"
            )

        store = self.state_store
        snapshot_id = snapshot_id_for_installation(info)
        try:
            snapshot = store.load_snapshot(snapshot_id)
        except (OSError, ValueError):
            snapshot = None

        if snapshot is None and pm.integration_hooks:
            snapshot = replace(
                self.build_snapshot(pm, install_root_path, host_str),
                snapshot_id=snapshot_id,
                repo_id=info.repo_id,
            )
            self.publish_snapshot(snapshot)

        desired = self.desired_managed_files(host_str)
        sync_managed_files(desired, store, {}, self._dirs.data_home)
