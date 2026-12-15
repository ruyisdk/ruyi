from dataclasses import dataclass
import os
import pathlib
import shutil
import tempfile
from typing import Any

from ruyi.ruyipkg.state import BoundInstallationStateStore

from ..cli.user_input import ask_for_yesno_confirmation
from ..config import DEFAULT_APP_NAME, GlobalConfig
from ..i18n import _
from ..log import RuyiLogger
from ..telemetry.scope import TelemetryScope
from ..utils.xdg_basedir import XDGBaseDir
from .atom import Atom
from .composite_repo import CompositeRepo
from .distfile import Distfile
from .host import RuyiHost
from .host_compat import (
    HostCompatChecker,
    HostCompatStatus,
    PackageHostCompat,
    format_problem,
)
from .integrations.model import InstallationIdentity
from .integrations.service import (
    IntegrationService,
    desired_managed_files,
    is_integration_eligible_host,
    snapshot_id_for_package,
)
from .integrations.state import IntegrationStateStore
from .integrations.sync import (
    IntegrationConflictError,
    preflight_managed_files,
    sync_managed_files,
)
from .pkg_manifest import BoundPackageManifest
from .unpack import ensure_unpack_cmd_for_method


def is_root_likely_populated(root: str) -> bool:
    try:
        return any(os.scandir(root))
    except FileNotFoundError:
        return False


def do_extract_atoms(
    cfg: GlobalConfig,
    mr: CompositeRepo,
    atom_strs: set[str],
    *,
    canonicalized_host: str | RuyiHost,
    dest_dir: os.PathLike[Any] | None,  # None for CWD
    extract_without_subdir: bool,
    fetch_only: bool,
) -> int:
    logger = cfg.logger
    logger.D(f"about to extract for host {canonicalized_host}: {atom_strs}")

    mr = cfg.repo

    for a_str in atom_strs:
        a = Atom.parse(a_str)
        pm = a.match_in_repo(mr, cfg.include_prereleases)
        if pm is None:
            logger.F(
                _("atom {atom} matches no package in the repository").format(
                    atom=a_str,
                )
            )
            return 1

        sv = pm.service_level
        if sv.has_known_issues:
            logger.W(_("package has known issue(s)"))
            for s in sv.render_known_issues(pm.repo.messages, cfg.lang_code):
                logger.I(s)

        ret = _do_extract_pkg(
            cfg,
            pm,
            canonicalized_host=canonicalized_host,
            fetch_only=fetch_only,
            dest_dir=dest_dir,
            extract_without_subdir=extract_without_subdir,
        )
        if ret != 0:
            return ret

    return 0


def _do_extract_pkg(
    cfg: GlobalConfig,
    pm: BoundPackageManifest,
    *,
    canonicalized_host: str | RuyiHost,
    dest_dir: os.PathLike[Any] | None,  # None for CWD
    extract_without_subdir: bool,
    fetch_only: bool,
) -> int:
    logger = cfg.logger

    pkg_name = pm.name_for_installation

    if not extract_without_subdir:
        # extract into a subdirectory named <pkg_name>-<version>
        subdir_name = pm.name_for_installation
        if dest_dir is None:
            dest_dir = pathlib.Path(subdir_name)
        else:
            dest_dir = pathlib.Path(dest_dir) / subdir_name

    logger.D(f"about to extract {pm} to {dest_dir}")

    # Make sure destination directory exists
    if dest_dir is not None:
        dest_dir = pathlib.Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)

    bm = pm.binary_metadata
    sm = pm.source_metadata
    if bm is None and sm is None:
        logger.F(
            _("don't know how to extract package [green]{pkg}[/]").format(
                pkg=pkg_name,
            )
        )
        return 2

    if bm is not None and sm is not None:
        logger.F(
            _(
                "cannot handle package [green]{pkg}[/]: package is both binary and source"
            ).format(
                pkg=pkg_name,
            )
        )
        return 2

    distfiles_for_host: list[str] | None = None
    if bm is not None:
        distfiles_for_host = bm.get_distfile_names_for_host(canonicalized_host)
    elif sm is not None:
        distfiles_for_host = sm.get_distfile_names_for_host(canonicalized_host)

    if not distfiles_for_host:
        logger.F(
            _("package [green]{pkg}[/] declares no distfile for host {host}").format(
                pkg=pkg_name,
                host=canonicalized_host,
            )
        )
        return 2

    dfs = pm.distfiles

    for df_name in distfiles_for_host:
        df_decl = dfs[df_name]
        ensure_unpack_cmd_for_method(logger, df_decl.unpack_method)
        df = Distfile(df_decl, pm.repo)
        df.ensure(cfg)

        if fetch_only:
            logger.D("skipping extraction because [yellow]--fetch-only[/] is given")
            continue

        logger.I(
            _("extracting [green]{distfile}[/] for package [green]{pkg}[/]").format(
                distfile=df_name,
                pkg=pkg_name,
            )
        )
        # unpack into destination
        df.unpack(dest_dir, logger)

    if not fetch_only:
        # None is the unpack helper's CWD sentinel; report it as a real path.
        reported_dest_dir = pathlib.Path(".") if dest_dir is None else dest_dir
        logger.I(
            _("package [green]{pkg}[/] has been extracted to {dest_dir}").format(
                pkg=pkg_name,
                dest_dir=reported_dest_dir,
            )
        )

    return 0


def _log_preinstall_notices(
    logger: RuyiLogger,
    pm: BoundPackageManifest,
    lang_code: str,
) -> None:
    """Emit user-facing notices about a package right before installing it."""

    sv = pm.service_level
    if sv.has_known_issues:
        logger.W(_("package has known issue(s)"))
        for s in sv.render_known_issues(pm.repo.messages, lang_code):
            logger.I(s)

    if pm.is_ruyisdk_certified:
        logger.I(_("this package is [bold green]RuyiSDK Certified[/]"))


def _warn_host_compat(
    logger: RuyiLogger,
    pm: BoundPackageManifest,
    compat: PackageHostCompat,
) -> None:
    if compat.status is not HostCompatStatus.LikelyIncompatible:
        return

    logger.W(
        _("package [green]{pkg}[/] may not be compatible with this host").format(
            pkg=pm.name_for_installation,
        )
    )
    for problem in compat.problems:
        logger.I(format_problem(problem))


def _do_resync_integrations_atoms(
    config: GlobalConfig,
    mr: CompositeRepo,
    atom_strs: set[str],
    canonicalized_host: str | RuyiHost,
) -> int:
    logger = config.logger
    bis = BoundInstallationStateStore(config.ruyipkg_global_state, mr)
    for a_str in atom_strs:
        a = Atom.parse(a_str)
        pm = a.match_in_repo(bis, config.include_prereleases)
        if pm is None:
            logger.F(
                _("atom [yellow]{atom}[/] is non-existent or not installed").format(
                    atom=a_str,
                )
            )
            return 1

        host = str(canonicalized_host) if pm.binary_metadata is not None else ""
        info = config.ruyipkg_global_state.get_installation(
            pm.repo_id,
            pm.category,
            pm.name,
            pm.ver,
            host,
        )
        if info is None:
            logger.F(
                _("atom [yellow]{atom}[/] is non-existent or not installed").format(
                    atom=a_str,
                )
            )
            return 1

        ret = _resync_integration_phase(
            config,
            mr,
            pm,
            info.install_path,
            info.host,
        )
        if ret != 0:
            return ret
    return 0


def do_install_atoms(
    config: GlobalConfig,
    mr: CompositeRepo,
    atom_strs: set[str],
    *,
    canonicalized_host: str | RuyiHost,
    fetch_only: bool,
    reinstall: bool,
    resync_integrations: bool = False,
    allow_probing_host: bool = True,
) -> int:
    logger = config.logger
    logger.D(f"about to install for host {canonicalized_host}: {atom_strs}")

    if resync_integrations:
        return _do_resync_integrations_atoms(
            config,
            mr,
            atom_strs,
            canonicalized_host,
        )

    checker = HostCompatChecker(logger=logger) if allow_probing_host else None

    for a_str in atom_strs:
        a = Atom.parse(a_str)
        pm = a.match_in_repo(mr, config.include_prereleases)
        if pm is None:
            logger.F(
                _("atom {atom} matches no package in the repository").format(atom=a_str)
            )
            return 1
        pkg_name = pm.name_for_installation

        _log_preinstall_notices(logger, pm, config.lang_code)

        if checker is not None and pm.binary_metadata is not None:
            compat = checker.check(
                pm,
                canonicalized_host,
                allow_probing=allow_probing_host,
            )
            _warn_host_compat(logger, pm, compat)

        config.telemetry.record(
            TelemetryScope(mr.repo_id),
            "repo:package-install-v1",
            atom=a_str,
            host=canonicalized_host,
            pkg_category=pm.category,
            pkg_kinds=pm.kind,
            pkg_name=pm.name,
            pkg_version=pm.ver,
        )

        if pm.binary_metadata is not None:
            ret = _do_install_binary_pkg(
                config,
                mr,
                pm,
                canonicalized_host,
                fetch_only,
                reinstall,
            )
            if ret != 0:
                return ret
            continue

        if pm.blob_metadata is not None:
            ret = _do_install_blob_pkg(config, mr, pm, fetch_only, reinstall)
            if ret != 0:
                return ret
            continue

        # the user may be trying to fetch a source-only package with `ruyi install --fetch-only`,
        # so try that too for better UX
        if fetch_only and pm.source_metadata is not None:
            ret = _do_extract_pkg(
                config,
                pm,
                canonicalized_host=canonicalized_host,
                dest_dir=None,  # unused in this case
                extract_without_subdir=False,  # unused in this case
                fetch_only=fetch_only,
            )
            if ret != 0:
                return ret
            continue

        logger.F(
            _("don't know how to handle non-binary package [green]{pkg}[/]").format(
                pkg=pkg_name,
            )
        )
        return 2

    return 0


def _resync_atom_arg(pm: BoundPackageManifest) -> str:
    return f"'{pm.category}/{pm.name}(=={pm.ver})'"


def _run_integration_phase(
    config: GlobalConfig,
    mr: CompositeRepo,
    pm: BoundPackageManifest,
    install_root: str,
    host: str,
) -> int:
    if not is_integration_eligible_host(host):
        return 0

    logger = config.logger
    try:
        service = IntegrationService(config, mr)
        if pm.integration_hooks:
            snapshot = service.build_snapshot(pm, install_root, host)
            service.publish_snapshot(snapshot)
        service.sync_desired_files(host)
    except Exception as exc:
        logger.F(
            _("integration setup for package [green]{pkg}[/] failed: {err}").format(
                pkg=pm.name_for_installation,
                err=str(exc),
            )
        )
        logger.I(
            _(
                "the package remains installed; run [yellow]ruyi install --resync-integrations {atom}[/] to retry integration setup"
            ).format(atom=_resync_atom_arg(pm))
        )
        return 1
    return 0


def _resync_integration_phase(
    config: GlobalConfig,
    mr: CompositeRepo,
    pm: BoundPackageManifest,
    install_root: str,
    host: str,
) -> int:
    if not is_integration_eligible_host(host):
        return 0

    logger = config.logger
    try:
        service = IntegrationService(config, mr)
        service.resync_package(pm, install_root, host)
    except Exception as exc:
        logger.F(
            _("integration resync for package [green]{pkg}[/] failed: {err}").format(
                pkg=pm.name_for_installation,
                err=str(exc),
            )
        )
        logger.I(
            _(
                "the package remains installed; run [yellow]ruyi install --resync-integrations {atom}[/] to retry integration setup"
            ).format(atom=_resync_atom_arg(pm))
        )
        return 1
    return 0


def _do_install_binary_pkg(
    config: GlobalConfig,
    mr: CompositeRepo,
    pm: BoundPackageManifest,
    canonicalized_host: str | RuyiHost,
    fetch_only: bool,
    reinstall: bool,
) -> int:
    logger = config.logger
    bm = pm.binary_metadata
    assert bm is not None

    pkg_name = pm.name_for_installation
    install_root = config.global_binary_install_root(str(canonicalized_host), pkg_name)

    rgs = config.ruyipkg_global_state
    is_installed = rgs.is_package_installed(
        pm.repo_id,
        pm.category,
        pm.name,
        pm.ver,
        str(canonicalized_host),
    )

    # Fallback to directory check if not tracked in state
    if not is_installed and is_root_likely_populated(install_root):
        is_installed = True

    if is_installed:
        if not reinstall:
            logger.I(
                _("skipping already installed package [green]{pkg}[/]").format(
                    pkg=pkg_name,
                )
            )
            return 0

        logger.W(
            _(
                "package [green]{pkg}[/] seems already installed; purging and re-installing due to [yellow]--reinstall[/]"
            ).format(pkg=pkg_name)
        )
        # Remove from state tracking before purging
        rgs.remove_installation(
            pm.repo_id,
            pm.category,
            pm.name,
            pm.ver,
            str(canonicalized_host),
        )
        shutil.rmtree(install_root)

    ir_parent = pathlib.Path(install_root).resolve().parent
    ir_parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".ruyi-tmp", dir=ir_parent) as tmp_root:
        ret = _do_install_binary_pkg_to(
            config,
            mr,
            pm,
            canonicalized_host,
            fetch_only,
            tmp_root,
        )
        if ret != 0:
            return ret
        os.rename(tmp_root, install_root)

    if not fetch_only:
        rgs.record_installation(
            repo_id=pm.repo_id,
            category=pm.category,
            name=pm.name,
            version=pm.ver,
            host=str(canonicalized_host),
            install_path=install_root,
        )
        if reinstall:
            IntegrationStateStore(
                pathlib.Path(config.ruyipkg_state_root)
            ).delete_snapshot(
                snapshot_id_for_package(
                    pm.repo_id,
                    pm.category,
                    pm.name,
                    pm.ver,
                    str(canonicalized_host),
                )
            )

    repo_tag = f" [dim]\\[{pm.repo_id}][/]" if len(config.repo_entries) > 1 else ""
    logger.I(
        _(
            "package [green]{pkg}[/]{repo_tag} installed to [yellow]{install_root}[/]"
        ).format(
            pkg=pkg_name,
            repo_tag=repo_tag,
            install_root=install_root,
        )
    )
    if not fetch_only:
        ret = _run_integration_phase(
            config,
            mr,
            pm,
            install_root,
            str(canonicalized_host),
        )
        if ret != 0:
            return ret
    return 0


def _do_install_binary_pkg_to(
    config: GlobalConfig,
    mr: CompositeRepo,
    pm: BoundPackageManifest,
    canonicalized_host: str | RuyiHost,
    fetch_only: bool,
    install_root: str,
) -> int:
    logger = config.logger
    bm = pm.binary_metadata
    assert bm is not None

    dfs = pm.distfiles

    pkg_name = pm.name_for_installation
    distfiles_for_host = bm.get_distfile_names_for_host(str(canonicalized_host))
    if not distfiles_for_host:
        logger.F(
            _("package [green]{pkg}[/] declares no binary for host {host}").format(
                pkg=pkg_name,
                host=canonicalized_host,
            )
        )
        return 2

    for df_name in distfiles_for_host:
        df_decl = dfs[df_name]
        ensure_unpack_cmd_for_method(logger, df_decl.unpack_method)
        df = Distfile(df_decl, pm.repo)
        df.ensure(config)

        if fetch_only:
            logger.D(
                _("skipping installation because [yellow]--fetch-only[/] is given")
            )
            continue

        logger.I(
            _("extracting [green]{distfile}[/] for package [green]{pkg}[/]").format(
                distfile=df_name,
                pkg=pkg_name,
            )
        )
        df.unpack(install_root, logger)

    return 0


def _do_install_blob_pkg(
    config: GlobalConfig,
    mr: CompositeRepo,
    pm: BoundPackageManifest,
    fetch_only: bool,
    reinstall: bool,
) -> int:
    logger = config.logger
    bm = pm.blob_metadata
    assert bm is not None

    pkg_name = pm.name_for_installation
    install_root = config.global_blob_install_root(pkg_name)

    rgs = config.ruyipkg_global_state
    is_installed = rgs.is_package_installed(
        pm.repo_id,
        pm.category,
        pm.name,
        pm.ver,
        "",  # host is "" for blob packages
    )

    # Fallback to directory check if not tracked in state
    if not is_installed and is_root_likely_populated(install_root):
        is_installed = True

    if is_installed:
        if not reinstall:
            logger.I(
                _("skipping already installed package [green]{pkg}[/]").format(
                    pkg=pkg_name,
                )
            )
            return 0

        logger.W(
            _(
                "package [green]{pkg}[/] seems already installed; purging and re-installing due to [yellow]--reinstall[/]"
            ).format(pkg=pkg_name)
        )
        # Remove from state tracking before purging
        rgs.remove_installation(
            pm.repo_id,
            pm.category,
            pm.name,
            pm.ver,
            "",
        )
        shutil.rmtree(install_root)

    ir_parent = pathlib.Path(install_root).resolve().parent
    ir_parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".ruyi-tmp", dir=ir_parent) as tmp_root:
        ret = _do_install_blob_pkg_to(
            config,
            mr,
            pm,
            fetch_only,
            tmp_root,
        )
        if ret != 0:
            return ret
        os.rename(tmp_root, install_root)

    if not fetch_only:
        rgs.record_installation(
            repo_id=pm.repo_id,
            category=pm.category,
            name=pm.name,
            version=pm.ver,
            host="",  # Empty for blob packages
            install_path=install_root,
        )
        if reinstall:
            IntegrationStateStore(
                pathlib.Path(config.ruyipkg_state_root)
            ).delete_snapshot(
                snapshot_id_for_package(
                    pm.repo_id,
                    pm.category,
                    pm.name,
                    pm.ver,
                    "",
                )
            )

    logger.I(
        _("package [green]{pkg}[/] installed to [yellow]{install_root}[/]").format(
            pkg=pkg_name,
            install_root=install_root,
        )
    )
    if not fetch_only:
        ret = _run_integration_phase(config, mr, pm, install_root, "")
        if ret != 0:
            return ret
    return 0


def _do_install_blob_pkg_to(
    config: GlobalConfig,
    mr: CompositeRepo,
    pm: BoundPackageManifest,
    fetch_only: bool,
    install_root: str,
) -> int:
    logger = config.logger
    bm = pm.blob_metadata
    assert bm is not None

    pkg_name = pm.name_for_installation
    dfs = pm.distfiles
    distfile_names = bm.get_distfile_names()
    if not distfile_names:
        logger.F(
            _("package [green]{pkg}[/] declares no blob distfile").format(pkg=pkg_name)
        )
        return 2

    for df_name in distfile_names:
        df_decl = dfs[df_name]
        ensure_unpack_cmd_for_method(logger, df_decl.unpack_method)
        df = Distfile(df_decl, pm.repo)
        df.ensure(config)

        if fetch_only:
            logger.D(
                _("skipping installation because [yellow]--fetch-only[/] is given")
            )
            continue

        logger.I(
            _("extracting [green]{distfile}[/] for package [green]{pkg}[/]").format(
                distfile=df_name,
                pkg=pkg_name,
            )
        )
        df.unpack_or_symlink(install_root, logger)

    return 0


def _remove_integrations_for_uninstall(
    config: GlobalConfig,
    pm: BoundPackageManifest,
    host: str,
) -> int:
    if not is_integration_eligible_host(host):
        return 0

    logger = config.logger
    pkg_name = pm.name_for_installation
    store = IntegrationStateStore(pathlib.Path(config.ruyipkg_state_root))
    data_home = XDGBaseDir(DEFAULT_APP_NAME).data_home
    try:
        desired = desired_managed_files(
            config,
            store,
            host,
            exclude=InstallationIdentity(
                category=pm.category,
                name=pm.name,
                version=pm.ver,
                host=host,
            ),
            data_home=data_home,
        )
        preflight_managed_files(desired, store, {}, data_home)
    except IntegrationConflictError as exc:
        logger.F(
            _(
                "cannot uninstall package [green]{pkg}[/]: integration managed file conflict: {err}"
            ).format(pkg=pkg_name, err=str(exc))
        )
        return 1
    except Exception as exc:
        logger.F(
            _(
                "failed to prepare integration removal for package [green]{pkg}[/]: {err}"
            ).format(pkg=pkg_name, err=str(exc))
        )
        return 1

    snapshot_id = snapshot_id_for_package(
        pm.repo_id,
        pm.category,
        pm.name,
        pm.ver,
        host,
    )
    try:
        snapshot = store.load_snapshot(snapshot_id)
    except (OSError, ValueError):
        snapshot = None
    snapshot_blobs: dict[str, bytes] = {}
    if snapshot is not None:
        for entry in snapshot.files:
            if entry.representation != "file":
                continue
            try:
                snapshot_blobs[entry.hash] = store.load_blob(entry.hash)
            except (OSError, ValueError):
                pass

    rgs = config.ruyipkg_global_state
    existing_info = rgs.get_installation(
        pm.repo_id,
        pm.category,
        pm.name,
        pm.ver,
        host,
    )
    rgs.remove_installation(
        pm.repo_id,
        pm.category,
        pm.name,
        pm.ver,
        host,
    )
    store.delete_snapshot(snapshot_id)
    try:
        sync_managed_files(desired, store, {}, data_home)
    except Exception as exc:
        for content in snapshot_blobs.values():
            try:
                store.save_blob(content)
            except Exception:
                pass
        if snapshot is not None:
            try:
                store.save_snapshot(snapshot)
            except Exception:
                pass
        try:
            rgs.record_installation(
                repo_id=pm.repo_id,
                category=pm.category,
                name=pm.name,
                version=pm.ver,
                host=host,
                install_path=(
                    existing_info.install_path
                    if existing_info is not None
                    else (
                        config.global_blob_install_root(pkg_name)
                        if pm.blob_metadata is not None
                        else config.global_binary_install_root(host, pkg_name)
                    )
                ),
            )
        except Exception:
            pass
        logger.F(
            _(
                "failed to remove integrations for package [green]{pkg}[/]: {err}"
            ).format(pkg=pkg_name, err=str(exc))
        )
        return 1
    return 0


def remove_all_integrations(config: GlobalConfig) -> int:
    logger = config.logger
    store = IntegrationStateStore(pathlib.Path(config.ruyipkg_state_root))
    data_home = XDGBaseDir(DEFAULT_APP_NAME).data_home
    try:
        sync_managed_files({}, store, {}, data_home)
    except Exception as exc:
        logger.F(
            _("failed to remove integration managed files: {err}").format(err=str(exc))
        )
        return 1
    return 0


@dataclass(frozen=True)
class _UninstallTarget:
    atom: str
    manifest: BoundPackageManifest


def do_uninstall_atoms(
    config: GlobalConfig,
    mr: CompositeRepo,
    atom_strs: set[str],
    *,
    canonicalized_host: str | RuyiHost,
    assume_yes: bool,
) -> int:
    logger = config.logger
    logger.D(f"about to uninstall for host {canonicalized_host}: {atom_strs}")

    bis = BoundInstallationStateStore(config.ruyipkg_global_state, mr)

    targets: list[_UninstallTarget] = []
    for a_str in atom_strs:
        a = Atom.parse(a_str)
        pm = a.match_in_repo(bis, config.include_prereleases)
        if pm is None:
            logger.F(
                _("atom [yellow]{atom}[/] is non-existent or not installed").format(
                    atom=a_str,
                )
            )
            return 1
        targets.append(_UninstallTarget(atom=a_str, manifest=pm))

    if not targets:
        logger.I(_("no packages to uninstall"))
        return 0

    logger.I(_("the following packages will be uninstalled:"))
    for target in targets:
        pm = target.manifest
        logger.I(
            _("  - [green]{category}/{name}[/] ({version})").format(
                category=pm.category,
                name=pm.name,
                version=pm.ver,
            )
        )

    if not assume_yes:
        if not ask_for_yesno_confirmation(logger, _("Proceed?"), default=False):
            logger.I(_("uninstallation aborted"))
            return 0

    for target in targets:
        a_str = target.atom
        pm = target.manifest
        pkg_name = pm.name_for_installation

        config.telemetry.record(
            TelemetryScope(mr.repo_id),
            "repo:package-uninstall-v1",
            atom=a_str,
            host=canonicalized_host,
            pkg_category=pm.category,
            pkg_kinds=pm.kind,
            pkg_name=pm.name,
            pkg_version=pm.ver,
        )

        if pm.binary_metadata is not None:
            ret = _do_uninstall_binary_pkg(
                config,
                pm,
                canonicalized_host,
            )
            if ret != 0:
                return ret
            continue

        if pm.blob_metadata is not None:
            ret = _do_uninstall_blob_pkg(config, pm)
            if ret != 0:
                return ret
            continue

        logger.F(
            _("don't know how to handle non-binary package [green]{pkg}[/]").format(
                pkg=pkg_name,
            )
        )
        return 2

    return 0


def _do_uninstall_binary_pkg(
    config: GlobalConfig,
    pm: BoundPackageManifest,
    canonicalized_host: str | RuyiHost,
) -> int:
    logger = config.logger
    bm = pm.binary_metadata
    assert bm is not None

    pkg_name = pm.name_for_installation
    install_root = config.global_binary_install_root(str(canonicalized_host), pkg_name)

    rgs = config.ruyipkg_global_state
    is_installed = rgs.is_package_installed(
        pm.repo_id,
        pm.category,
        pm.name,
        pm.ver,
        str(canonicalized_host),
    )

    # Check directory existence if the PM state says the package is not installed
    if not is_installed:
        if not os.path.exists(install_root):
            logger.I(
                _("skipping not-installed package [green]{pkg}[/]").format(
                    pkg=pkg_name,
                )
            )
            return 0

        # There may be potentially user-generated data in the directory,
        # let's be safe and fail the process.
        logger.F(
            _(
                "package [green]{pkg}[/] is not tracked as installed, but its directory [yellow]{install_root}[/] exists."
            ).format(pkg=pkg_name, install_root=install_root)
        )
        logger.I(_("Please remove it manually if you are sure it's safe to do so."))
        logger.I(
            _(
                "If you believe this is a bug, please file an issue at [yellow]https://github.com/ruyisdk/ruyi/issues[/]."
            )
        )
        return 1

    logger.I(_("uninstalling package [green]{pkg}[/]").format(pkg=pkg_name))
    ret = _remove_integrations_for_uninstall(
        config,
        pm,
        str(canonicalized_host),
    )
    if ret != 0:
        return ret

    if is_installed:
        rgs.remove_installation(
            pm.repo_id,
            pm.category,
            pm.name,
            pm.ver,
            str(canonicalized_host),
        )

    if os.path.exists(install_root):
        shutil.rmtree(install_root)

    logger.I(_("package [green]{pkg}[/] uninstalled").format(pkg=pkg_name))
    return 0


def _do_uninstall_blob_pkg(
    config: GlobalConfig,
    pm: BoundPackageManifest,
) -> int:
    logger = config.logger
    bm = pm.blob_metadata
    assert bm is not None

    pkg_name = pm.name_for_installation
    install_root = config.global_blob_install_root(pkg_name)

    rgs = config.ruyipkg_global_state
    is_installed = rgs.is_package_installed(
        pm.repo_id,
        pm.category,
        pm.name,
        pm.ver,
        "",  # host is "" for blob packages
    )

    # Check directory existence if the PM state says the package is not installed
    if not is_installed:
        if not os.path.exists(install_root):
            logger.I(
                _("skipping not-installed package [green]{pkg}[/]").format(
                    pkg=pkg_name,
                )
            )
            return 0

        # There may be potentially user-generated data in the directory,
        # let's be safe and fail the process.
        logger.F(
            _(
                "package [green]{pkg}[/] is not tracked as installed, but its directory [yellow]{install_root}[/] exists."
            ).format(pkg=pkg_name, install_root=install_root)
        )
        logger.I(_("Please remove it manually if you are sure it's safe to do so."))
        logger.I(
            _(
                "If you believe this is a bug, please file an issue at [yellow]https://github.com/ruyisdk/ruyi/issues[/]."
            )
        )
        return 1

    logger.I(_("uninstalling package [green]{pkg}[/]").format(pkg=pkg_name))
    ret = _remove_integrations_for_uninstall(config, pm, "")
    if ret != 0:
        return ret

    if is_installed:
        rgs.remove_installation(
            pm.repo_id,
            pm.category,
            pm.name,
            pm.ver,
            "",
        )

    if os.path.exists(install_root):
        shutil.rmtree(install_root)

    logger.I(_("package [green]{pkg}[/] uninstalled").format(pkg=pkg_name))
    return 0
