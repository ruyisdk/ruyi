from collections.abc import Iterable, Sequence
import datetime
from functools import cached_property
import locale
from os import PathLike
import os.path
import pathlib
import sys
from typing import (
    TYPE_CHECKING,
    Any,
    Final,
    NotRequired,
    Self,
    TypedDict,
)

if TYPE_CHECKING:
    from ..log import RuyiLogger
    from ..ruyipkg.composite_repo import CompositeRepo
    from ..ruyipkg.repo import MetadataRepo, RepoEntry
    from ..ruyipkg.state import RuyipkgGlobalStateStore
    from ..telemetry.provider import TelemetryProvider
    from ..utils.global_mode import ProvidesGlobalMode
    from ..utils.xdg_basedir import XDGPathEntry
    from .news import NewsReadStatusStore

import babel

# not sure why Pyright insists on individual imports
# otherwise, at the use site (`except babel.core.UnknownLocaleError`):
#   error: "core" is not a known attribute of module "babel" (reportAttributeAccessIssue)
from babel.core import UnknownLocaleError

from ..i18n import _
from . import errors, schema

if sys.platform == "linux":
    PRESET_GLOBAL_CONFIG_LOCATIONS: Final[list[str]] = [
        # TODO: enable distro packagers to customize the $PREFIX to suit their
        # particular FS layout if necessary.
        "/usr/share/ruyi/config.toml",
        "/usr/local/share/ruyi/config.toml",
    ]
else:
    PRESET_GLOBAL_CONFIG_LOCATIONS: Final[list[str]] = []

DEFAULT_APP_NAME: Final = "ruyi"
DEFAULT_REPO_URL: Final = "https://github.com/ruyisdk/packages-index.git"
DEFAULT_REPO_BRANCH: Final = "main"
DEFAULT_TELEMETRY_MODE: Final = "local"  # "off", "local", "on"


def get_host_path_fragment_for_binary_install_dir(canonicalized_host: str) -> str:
    # e.g. linux/amd64 -> amd64; "windows/amd64" -> "windows-amd64"
    if canonicalized_host.startswith("linux/"):
        return canonicalized_host[6:]
    return canonicalized_host.replace("/", "-")


def _get_lang_code() -> str:
    lang = locale.getlocale()[0]
    return lang or "en_US"


def _get_optional_bool(
    value: object,
    key: str,
    logger: "RuyiLogger",
) -> bool | None:
    """Validate an optional boolean value read from a TOML document.

    Values such as the string ``"false"`` are truthy in Python, so only
    accept real booleans and warn about anything else instead of silently
    flipping the meaning of the setting.
    """
    if value is None or isinstance(value, bool):
        return value

    logger.W(
        _(
            "ignoring config key [yellow]'{key}'[/] with invalid value {value!r}: expected a boolean"
        ).format(key=key, value=value)
    )
    return None


def _get_bool_config_value(
    value: object,
    key: str,
    logger: "RuyiLogger",
    *,
    default: bool = False,
) -> bool:
    """Like :func:`_get_optional_bool`, but substitute a default when the
    key is absent or its value is invalid."""
    parsed = _get_optional_bool(value, key, logger)
    return default if parsed is None else parsed


class GlobalConfigPackagesType(TypedDict):
    prereleases: "NotRequired[bool]"


class GlobalConfigRepoType(TypedDict):
    local: "NotRequired[str]"
    remote: "NotRequired[str]"
    branch: "NotRequired[str]"
    active: "NotRequired[bool]"
    priority: "NotRequired[int]"

    disabled: "NotRequired[bool]"
    """Deprecated; use `active` instead."""


class GlobalConfigInstallationType(TypedDict):
    # Undocumented: whether OOBE is globally disabled for this Ruyi installation.
    #
    # Can be used by distro packagers (by placing a config file in /etc/xdg/ruyi)
    # to make ruyi adhere to packaging policies.
    disable_oobe: "NotRequired[bool]"

    # Undocumented: whether telemetry is disabled by default for this Ruyi
    # installation.
    #
    # When this option is on, the default telemetry mode would become "off"
    # instead of "local".
    #
    # Can be used by distro packagers (by placing a config file in /etc/xdg/ruyi)
    # to make ruyi adhere to packaging policies.
    disable_telemetry_by_default: "NotRequired[bool]"

    # Undocumented: whether this Ruyi installation is externally managed.
    #
    # Can be used by distro packagers (by placing a config file in /etc/xdg/ruyi)
    # to signify this status to an official Ruyi build (where IS_PACKAGED is
    # True), to prevent e.g. accidental self-uninstallation.
    externally_managed: "NotRequired[bool]"


class GlobalConfigTelemetryType(TypedDict):
    mode: "NotRequired[str]"
    upload_consent: "NotRequired[datetime.datetime | str]"
    pm_telemetry_url: "NotRequired[str]"


class GlobalConfigReposEntryType(TypedDict):
    id: str
    name: "NotRequired[str]"
    remote: "NotRequired[str]"
    branch: "NotRequired[str]"
    local: "NotRequired[str]"
    priority: "NotRequired[int]"
    active: "NotRequired[bool]"


class GlobalConfigRootType(TypedDict):
    installation: "NotRequired[GlobalConfigInstallationType]"
    packages: "NotRequired[GlobalConfigPackagesType]"
    repo: "NotRequired[GlobalConfigRepoType]"
    repos: "NotRequired[list[GlobalConfigReposEntryType]]"
    telemetry: "NotRequired[GlobalConfigTelemetryType]"


class GlobalConfig:
    def __init__(self, gm: "ProvidesGlobalMode", logger: "RuyiLogger") -> None:
        from ..utils.xdg_basedir import XDGBaseDir

        self._gm = gm
        self._logger = logger

        # all defaults
        self.override_repo_dir: str | None = None
        self.override_repo_url: str | None = None
        self.override_repo_branch: str | None = None
        self.include_prereleases = False
        self.is_installation_externally_managed = False
        self.is_installation_oobe_disabled = False
        self.is_installation_telemetry_disabled_by_default = False

        self._lang_code = _get_lang_code()

        self._dirs = XDGBaseDir(DEFAULT_APP_NAME)

        self._telemetry_mode: str | None = None
        self._telemetry_upload_consent: datetime.datetime | None = None
        self._telemetry_pm_telemetry_url: str | None = None

        self.is_default_repo_active = True
        self.repo_priority = 0
        self._extra_repo_entries: list[RepoEntry] = []

    @property
    def logger(self) -> "RuyiLogger":
        return self._logger

    def _apply_config(
        self,
        config_data: GlobalConfigRootType,
        *,
        is_global_scope: bool,
    ) -> None:
        if ins_cfg := config_data.get(schema.SECTION_INSTALLATION):
            if is_global_scope:
                self.is_installation_externally_managed = _get_bool_config_value(
                    ins_cfg.get(schema.KEY_INSTALLATION_EXTERNALLY_MANAGED),
                    schema.KEY_INSTALLATION_EXTERNALLY_MANAGED,
                    self.logger,
                )

                self.is_installation_oobe_disabled = _get_bool_config_value(
                    ins_cfg.get(schema.KEY_INSTALLATION_DISABLE_OOBE),
                    schema.KEY_INSTALLATION_DISABLE_OOBE,
                    self.logger,
                )

                self.is_installation_telemetry_disabled_by_default = (
                    _get_bool_config_value(
                        ins_cfg.get(
                            schema.KEY_INSTALLATION_DISABLE_TELEMETRY_BY_DEFAULT
                        ),
                        schema.KEY_INSTALLATION_DISABLE_TELEMETRY_BY_DEFAULT,
                        self.logger,
                    )
                )
            else:
                self.logger.W(
                    _(
                        "the config section [yellow]'{section}'[/] cannot be set from user config; ignoring"
                    ).format(
                        section=schema.SECTION_INSTALLATION,
                    ),
                )

        if pkgs_cfg := config_data.get(schema.SECTION_PACKAGES):
            self.include_prereleases = _get_bool_config_value(
                pkgs_cfg.get(schema.KEY_PACKAGES_PRERELEASES),
                schema.KEY_PACKAGES_PRERELEASES,
                self.logger,
            )

        if repo_cfg := config_data.get(schema.SECTION_REPO):
            self.override_repo_dir = repo_cfg.get(schema.KEY_REPO_LOCAL, None)
            self.override_repo_url = repo_cfg.get(schema.KEY_REPO_REMOTE, None)
            self.override_repo_branch = repo_cfg.get(schema.KEY_REPO_BRANCH, None)

            active = _get_optional_bool(
                repo_cfg.get(schema.KEY_REPO_ACTIVE),
                schema.KEY_REPO_ACTIVE,
                self.logger,
            )
            if active is not None:
                self.is_default_repo_active = active
                if schema.KEY_REPO_DISABLED in repo_cfg:
                    self.logger.W(
                        _(
                            "the config key [yellow]'{key}'[/] is ignored because [yellow]'{winning_key}'[/] takes priority"
                        ).format(
                            key=schema.KEY_REPO_DISABLED,
                            winning_key=schema.KEY_REPO_ACTIVE,
                        )
                    )
            else:
                old_disable_status = _get_optional_bool(
                    repo_cfg.get(schema.KEY_REPO_DISABLED),
                    schema.KEY_REPO_DISABLED,
                    self.logger,
                )
                if old_disable_status is not None:
                    self.is_default_repo_active = not old_disable_status
                    self.logger.W(
                        _(
                            "the config key [yellow]'{old}'[/] is deprecated; please migrate to [yellow]'{new}'[/]"
                        ).format(
                            old=schema.KEY_REPO_DISABLED,
                            new=schema.KEY_REPO_ACTIVE,
                        )
                    )
                else:
                    # Neither override is set, default to active
                    self.is_default_repo_active = True

            self.repo_priority = repo_cfg.get(
                schema.KEY_REPO_PRIORITY, self.repo_priority
            )

            if self.override_repo_dir:
                if not pathlib.Path(self.override_repo_dir).is_absolute():
                    self.logger.W(
                        _(
                            "the local repo path '{path}' is not absolute; ignoring"
                        ).format(
                            path=self.override_repo_dir,
                        )
                    )
                    self.override_repo_dir = None

        if tele_cfg := config_data.get(schema.SECTION_TELEMETRY):
            self._telemetry_mode = tele_cfg.get(schema.KEY_TELEMETRY_MODE, None)
            self._telemetry_pm_telemetry_url = tele_cfg.get(
                schema.KEY_TELEMETRY_PM_TELEMETRY_URL,
                None,
            )

            self._telemetry_upload_consent = None
            if consent := tele_cfg.get(schema.KEY_TELEMETRY_UPLOAD_CONSENT, None):
                if isinstance(consent, datetime.datetime):
                    self._telemetry_upload_consent = consent

        if repos_cfg := config_data.get(schema.SECTION_REPOS):
            self._parse_repos_config(repos_cfg, is_system=is_global_scope)

    def _parse_repos_config(
        self,
        repos_cfg: "list[GlobalConfigReposEntryType]",
        *,
        is_system: bool = False,
    ) -> None:
        from ..ruyipkg.repo import (
            DEFAULT_REPO_ID,
            DEFAULT_REPO_PRIORITY,
            REPO_ID_PATTERN,
            RepoEntry,
        )

        seen_ids: set[str] = {e.id for e in self._extra_repo_entries}
        new_entries: list[RepoEntry] = []

        for entry_data in repos_cfg:
            repo_id = entry_data.get(schema.KEY_REPOS_ID, "")
            if not repo_id or not REPO_ID_PATTERN.match(repo_id):
                self.logger.W(
                    _(r"ignoring \[\[repos]] entry with invalid id: '{id}'").format(
                        id=repo_id
                    )
                )
                continue

            if repo_id == DEFAULT_REPO_ID:
                self.logger.W(
                    _(
                        r"ignoring \[\[repos]] entry with reserved id '{id}'; "
                        r"use \[repo] to configure the default repository"
                    ).format(id=repo_id)
                )
                continue

            if repo_id in seen_ids:
                if not is_system:
                    # A user-scope entry may override a system-scope entry by
                    # merging user-supplied fields on top of the system defaults.
                    for i, existing in enumerate(self._extra_repo_entries):
                        if existing.id == repo_id and existing.is_system:
                            self._extra_repo_entries[i] = RepoEntry(
                                id=existing.id,
                                name=entry_data.get(
                                    schema.KEY_REPOS_NAME, existing.name
                                ),
                                remote=entry_data.get(
                                    schema.KEY_REPOS_REMOTE, existing.remote or ""
                                ),
                                branch=entry_data.get(
                                    schema.KEY_REPOS_BRANCH, existing.branch
                                ),
                                local_path=entry_data.get(
                                    schema.KEY_REPOS_LOCAL, existing.local_path
                                ),
                                priority=entry_data.get(
                                    schema.KEY_REPOS_PRIORITY, existing.priority
                                ),
                                active=_get_bool_config_value(
                                    entry_data.get(schema.KEY_REPOS_ACTIVE),
                                    schema.KEY_REPOS_ACTIVE,
                                    self.logger,
                                    default=existing.active,
                                ),
                                is_system=False,
                            )
                            break
                    else:
                        self.logger.W(
                            _(
                                r"ignoring duplicate \[\[repos]] entry with id '{id}'"
                            ).format(id=repo_id)
                        )
                    continue
                else:
                    self.logger.W(
                        _(
                            r"ignoring duplicate \[\[repos]] entry with id '{id}'"
                        ).format(id=repo_id)
                    )
                    continue

            remote = entry_data.get(schema.KEY_REPOS_REMOTE, "")
            local_path = entry_data.get(schema.KEY_REPOS_LOCAL, None)
            if not remote and not local_path:
                self.logger.W(
                    _(
                        r"ignoring \[\[repos]] entry '{id}': "
                        r"at least one of 'remote' or 'local' must be set"
                    ).format(id=repo_id)
                )
                continue

            if local_path and not pathlib.Path(local_path).is_absolute():
                self.logger.W(
                    _(
                        r"ignoring \[\[repos]] entry '{id}': "
                        r"the local path '{path}' is not absolute"
                    ).format(id=repo_id, path=local_path)
                )
                continue

            seen_ids.add(repo_id)
            new_entries.append(
                RepoEntry(
                    id=repo_id,
                    name=entry_data.get(schema.KEY_REPOS_NAME, repo_id),
                    remote=remote,
                    branch=entry_data.get(schema.KEY_REPOS_BRANCH, DEFAULT_REPO_BRANCH),
                    local_path=local_path,
                    priority=entry_data.get(
                        schema.KEY_REPOS_PRIORITY, DEFAULT_REPO_PRIORITY
                    ),
                    active=_get_bool_config_value(
                        entry_data.get(schema.KEY_REPOS_ACTIVE),
                        schema.KEY_REPOS_ACTIVE,
                        self.logger,
                        default=True,
                    ),
                    is_system=is_system,
                )
            )

        self._extra_repo_entries.extend(new_entries)

    def get_by_key(self, key: str | Sequence[str]) -> object:
        parsed_key = schema.parse_config_key(key)
        section, sel = parsed_key[0], parsed_key[1:]
        attr_name = self._get_attr_name_by_key(section, sel)
        if attr_name is None:
            raise errors.InvalidConfigKeyError(key)
        return getattr(self, attr_name)

    def set_by_key(self, key: str | Sequence[str], value: object) -> None:
        # We don't have to check for global-only keys here because this
        # method is only used for programmatic changes to the in-memory
        # config, not for loading from config files.
        parsed_key = schema.parse_config_key(key)
        section, sel = parsed_key[0], parsed_key[1:]
        attr_name = self._get_attr_name_by_key(section, sel)
        if attr_name is None:
            raise errors.InvalidConfigKeyError(key)
        schema.ensure_valid_config_kv(key, True, value)
        setattr(self, attr_name, value)

    @classmethod
    def _get_attr_name_by_key(cls, section: str, sel: list[str]) -> str | None:
        if section == schema.SECTION_INSTALLATION:
            return cls._get_section_installation(sel)
        elif section == schema.SECTION_PACKAGES:
            return cls._get_section_packages(sel)
        elif section == schema.SECTION_REPO:
            return cls._get_section_repo(sel)
        elif section == schema.SECTION_TELEMETRY:
            return cls._get_section_telemetry(sel)
        else:
            return None

    @classmethod
    def _get_section_installation(cls, selector: list[str]) -> str | None:
        if len(selector) != 1:
            return None
        leaf = selector[0]
        if leaf == schema.KEY_INSTALLATION_EXTERNALLY_MANAGED:
            return "is_installation_externally_managed"
        elif leaf == schema.KEY_INSTALLATION_DISABLE_OOBE:
            return "is_installation_oobe_disabled"
        elif leaf == schema.KEY_INSTALLATION_DISABLE_TELEMETRY_BY_DEFAULT:
            return "is_installation_telemetry_disabled_by_default"
        else:
            return None

    @classmethod
    def _get_section_packages(cls, selector: list[str]) -> str | None:
        if len(selector) != 1:
            return None
        leaf = selector[0]
        if leaf == schema.KEY_PACKAGES_PRERELEASES:
            return "include_prereleases"
        else:
            return None

    @classmethod
    def _get_section_repo(cls, selector: list[str]) -> str | None:
        if len(selector) != 1:
            return None
        leaf = selector[0]
        if leaf == schema.KEY_REPO_BRANCH:
            return "override_repo_branch"
        elif leaf == schema.KEY_REPO_LOCAL:
            return "override_repo_dir"
        elif leaf == schema.KEY_REPO_PRIORITY:
            return "repo_priority"
        elif leaf == schema.KEY_REPO_REMOTE:
            return "override_repo_url"
        elif leaf == schema.KEY_REPO_ACTIVE:
            return "is_default_repo_active"
        else:
            return None

    @classmethod
    def _get_section_telemetry(cls, selector: list[str]) -> str | None:
        if len(selector) != 1:
            return None
        leaf = selector[0]
        if leaf == schema.KEY_TELEMETRY_MODE:
            return "telemetry_mode"
        elif leaf == schema.KEY_TELEMETRY_PM_TELEMETRY_URL:
            return "override_pm_telemetry_url"
        elif leaf == schema.KEY_TELEMETRY_UPLOAD_CONSENT:
            return "telemetry_upload_consent_time"
        else:
            return None

    @property
    def argv0(self) -> str:
        return self._gm.argv0

    @property
    def main_file(self) -> str:
        return self._gm.main_file

    @property
    def self_exe(self) -> str:
        return self._gm.self_exe

    @property
    def is_debug(self) -> bool:
        return self._gm.is_debug

    @property
    def is_experimental(self) -> bool:
        return self._gm.is_experimental

    @property
    def is_packaged(self) -> bool:
        return self._gm.is_packaged

    @property
    def is_porcelain(self) -> bool:
        return self._gm.is_porcelain

    @property
    def is_telemetry_optout(self) -> bool:
        return self._gm.is_telemetry_optout

    @property
    def is_cli_autocomplete(self) -> bool:
        return self._gm.is_cli_autocomplete

    @property
    def venv_root(self) -> str | None:
        return self._gm.venv_root

    @property
    def lang_code(self) -> str:
        return self._lang_code

    @cached_property
    def babel_locale(self) -> babel.Locale:
        try:
            return babel.Locale.parse(self.lang_code)
        except UnknownLocaleError:
            # this can happen in case of unrecognized locale names, which
            # apparently falls back to "C"
            return babel.Locale.parse("en_US")

    @property
    def cache_root(self) -> os.PathLike[Any]:
        return self._dirs.app_cache

    @property
    def data_root(self) -> os.PathLike[Any]:
        return self._dirs.app_data

    @property
    def state_root(self) -> os.PathLike[Any]:
        return self._dirs.app_state

    @cached_property
    def news_read_status(self) -> "NewsReadStatusStore":
        from .news import NewsReadStatusStore

        filename = os.path.join(self.ensure_state_dir(), "news.read.txt")
        return NewsReadStatusStore(filename)

    @property
    def telemetry_root(self) -> os.PathLike[Any]:
        return pathlib.Path(self.ensure_state_dir()) / "telemetry"

    @cached_property
    def telemetry(self) -> "TelemetryProvider":
        from ..telemetry.provider import TelemetryProvider

        # for allowing minimal uploads when telemetry is off
        minimal_mode = self.telemetry_mode == "off"
        return TelemetryProvider(self, minimal_mode)

    @property
    def telemetry_mode(self) -> str:
        if self._telemetry_mode:
            return self._telemetry_mode
        if self.is_installation_telemetry_disabled_by_default:
            return "off"
        return DEFAULT_TELEMETRY_MODE

    @telemetry_mode.setter
    def telemetry_mode(self, mode: str) -> None:
        if mode not in ("off", "local", "on"):
            raise ValueError("telemetry mode must be one of: off, local, on")
        if self._gm.is_telemetry_optout and mode != "off":
            raise ValueError(
                "cannot enable telemetry when the environment variable opt-out is set"
            )
        self._telemetry_mode = mode

    @property
    def telemetry_upload_consent_time(self) -> datetime.datetime | None:
        return self._telemetry_upload_consent

    @telemetry_upload_consent_time.setter
    def telemetry_upload_consent_time(self, t: datetime.datetime | None) -> None:
        self._telemetry_upload_consent = t

    @property
    def override_pm_telemetry_url(self) -> str | None:
        return self._telemetry_pm_telemetry_url

    @override_pm_telemetry_url.setter
    def override_pm_telemetry_url(self, url: str | None) -> None:
        self._telemetry_pm_telemetry_url = url

    @cached_property
    def default_repo_dir(self) -> str:
        # Prefer the new repos/<id> layout if it exists, otherwise fall back
        # to the legacy packages-index/ path for pre-migration state.
        new_path = os.path.join(self.cache_root, "repos", "ruyisdk")
        if os.path.isdir(new_path):
            return new_path
        return os.path.join(self.cache_root, "packages-index")

    def get_repo_dir(self) -> str:
        import warnings

        warnings.warn(
            "get_repo_dir() is deprecated; use get_repo_dir_for_id(repo_id) instead",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.override_repo_dir or self.default_repo_dir

    def get_repo_dir_for_id(self, repo_id: str) -> str:
        """Return the local checkout path for a repo identified by ``repo_id``.

        If the matching ``RepoEntry`` has a ``local_path`` set, that path is
        returned directly; otherwise the default ``<cache>/repos/<id>/``
        location is used.
        """
        for entry in self.repo_entries:
            if entry.id == repo_id:
                return entry.resolve_root(self.cache_root)
        return os.path.join(self.cache_root, "repos", repo_id)

    @cached_property
    def have_overridden_repo_dir(self) -> bool:
        if not self.override_repo_dir:
            return False
        override_path = pathlib.Path(self.override_repo_dir)
        default_path = pathlib.Path(self.default_repo_dir)
        # we don't use samefile() here because the path may not exist
        return override_path.resolve() != default_path.resolve()

    def get_repo_url(self) -> str:
        return self.override_repo_url or DEFAULT_REPO_URL

    def get_repo_branch(self) -> str:
        return self.override_repo_branch or DEFAULT_REPO_BRANCH

    @cached_property
    def repo_entries(self) -> "list[RepoEntry]":
        from ..ruyipkg.repo import RepoEntry

        entries = [RepoEntry.from_legacy_config(self)]
        entries.extend(self._extra_repo_entries)
        entries.sort(key=lambda e: e.priority)
        return entries

    @cached_property
    def repo(self) -> "CompositeRepo":
        from ..ruyipkg.composite_repo import CompositeRepo

        self._ensure_repo_layout_migrated()
        return CompositeRepo(self.repo_entries, self)

    @cached_property
    def default_repo(self) -> "MetadataRepo":
        """Return the default (ruyisdk) MetadataRepo for code that truly
        needs a specific MetadataRepo instance.

        .. deprecated::
            Use ``self.repo`` (CompositeRepo) instead for multi-repo-aware
            access, or iterate ``self.repo_entries`` for specific repos.
        """
        import warnings

        warnings.warn(
            "default_repo is deprecated; use the CompositeRepo via .repo instead",
            DeprecationWarning,
            stacklevel=2,
        )
        self._ensure_repo_layout_migrated()
        return self.repo_entries[0].make_metadata_repo(self)

    def _ensure_repo_layout_migrated(self) -> None:
        """Run the one-time migration from packages-index/ to repos/ruyisdk/
        if the user has not overridden the repo directory."""
        if self.override_repo_dir:
            return

        from ..ruyipkg.migration import migrate_repo_dir

        migrate_repo_dir(str(self.cache_root), self.logger)

    def ensure_distfiles_dir(self) -> str:
        path = pathlib.Path(self.ensure_cache_dir()) / "distfiles"
        path.mkdir(parents=True, exist_ok=True)
        return str(path)

    def global_binary_install_root(self, host: str, slug: str) -> str:
        host_path = get_host_path_fragment_for_binary_install_dir(host)
        path = pathlib.Path(self.ensure_data_dir()) / "binaries" / host_path / slug
        return str(path)

    def global_blob_install_root(self, slug: str) -> str:
        path = pathlib.Path(self.ensure_data_dir()) / "blobs" / slug
        return str(path)

    def lookup_binary_install_dir(self, host: str, slug: str) -> PathLike[Any] | None:
        host_path = get_host_path_fragment_for_binary_install_dir(host)
        for data_dir in self._dirs.app_data_dirs:
            p = data_dir.path / "binaries" / host_path / slug
            if p.exists():
                return p
        return None

    @property
    def ruyipkg_state_root(self) -> os.PathLike[Any]:
        return pathlib.Path(self.ensure_state_dir()) / "ruyipkg"

    @cached_property
    def ruyipkg_global_state(self) -> "RuyipkgGlobalStateStore":
        from ..ruyipkg.state import RuyipkgGlobalStateStore

        return RuyipkgGlobalStateStore(self.ruyipkg_state_root)

    def ensure_data_dir(self) -> os.PathLike[Any]:
        p = self._dirs.app_data
        p.mkdir(parents=True, exist_ok=True)
        return p

    def ensure_cache_dir(self) -> os.PathLike[Any]:
        p = self._dirs.app_cache
        p.mkdir(parents=True, exist_ok=True)
        return p

    def ensure_config_dir(self) -> os.PathLike[Any]:
        p = self._dirs.app_config
        p.mkdir(parents=True, exist_ok=True)
        return p

    def ensure_state_dir(self) -> os.PathLike[Any]:
        p = self._dirs.app_state
        p.mkdir(parents=True, exist_ok=True)
        return p

    def iter_preset_configs(self) -> "Iterable[XDGPathEntry]":
        """
        Yields possible Ruyi config files in all preset config path locations,
        sorted by precedence from lowest to highest (so that each file may be
        simply applied consecutively).
        """

        from ..utils.xdg_basedir import XDGPathEntry

        for path in PRESET_GLOBAL_CONFIG_LOCATIONS:
            yield XDGPathEntry(pathlib.Path(path), True)

    def iter_xdg_configs(self) -> "Iterable[XDGPathEntry]":
        """
        Yields possible Ruyi config files in all XDG config paths, sorted by precedence
        from lowest to highest (so that each file may be simply applied consecutively).
        """

        from ..utils.xdg_basedir import XDGPathEntry

        entries = list(self._dirs.app_config_dirs)
        for e in reversed(entries):
            yield XDGPathEntry(e.path / "config.toml", e.is_global)

    @property
    def local_user_config_file(self) -> pathlib.Path:
        return self._dirs.app_config / "config.toml"

    def _try_apply_config_file(
        self,
        path: os.PathLike[Any],
        *,
        is_global_scope: bool,
    ) -> None:
        import tomlkit

        try:
            with open(path, "rb") as fp:
                data: Any = tomlkit.load(fp)
        except FileNotFoundError:
            return

        self.logger.D(f"applying config: {data}, is_global_scope={is_global_scope}")
        self._apply_config(data, is_global_scope=is_global_scope)

    @classmethod
    def load_from_config(cls, gm: "ProvidesGlobalMode", logger: "RuyiLogger") -> "Self":
        obj = cls(gm, logger)

        for config_path, is_global in obj.iter_preset_configs():
            obj.logger.D(f"trying config file from preset location: {config_path}")
            obj._try_apply_config_file(config_path, is_global_scope=is_global)

        for config_path, is_global in obj.iter_xdg_configs():
            obj.logger.D(f"trying config file from XDG path: {config_path}")
            obj._try_apply_config_file(config_path, is_global_scope=is_global)

        # let environment variable take precedence
        if gm.is_telemetry_optout:
            obj._telemetry_mode = "off"
            obj._telemetry_upload_consent = None

        return obj
