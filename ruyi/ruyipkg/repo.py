from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
import glob
import itertools
import os
import os.path
import pathlib
import re
import tomllib
from typing import (
    TYPE_CHECKING,
    Any,
    Final,
    NotRequired,
    TypedDict,
    TypeGuard,
    cast,
)
from urllib import parse

from pygit2 import GitError, clone_repository, discover_repository
from pygit2.repository import Repository
from rich.markup import escape as rich_escape

if TYPE_CHECKING:
    # pyright only works with semver 3.x
    from semver.version import Version
else:
    try:
        from semver.version import Version  # type: ignore[import-untyped,unused-ignore]
    except ModuleNotFoundError:
        # semver 2.x
        from semver import VersionInfo as Version  # type: ignore[import-untyped,unused-ignore]

from ..i18n import _
from ..log import RuyiLogger
from ..pluginhost.ctx import PluginHostContext
from ..telemetry.scope import TelemetryScopeConfig
from ..utils.git import RemoteGitProgressIndicator, pull_ff_or_die
from ..utils.porcelain import PorcelainEntity, PorcelainEntityType
from ..utils.url import urljoin_for_sure
from .entity import EntityStore
from .entity_provider import BaseEntityProvider, FSEntityProvider
from .msg import RepoMessageStore
from .news_store import NewsItemStore
from .pkg_manifest import (
    BoundPackageManifest,
    DistfileDecl,
    InputPackageManifestType,
    is_prerelease,
)
from .profile import PluginProfileProvider, ProfileEntityProvider, ProfileProxy
from .protocols import ProvidesPackageManifests

if TYPE_CHECKING:
    # for avoiding circular import
    from ..config import GlobalConfig
    from ..config.news import NewsReadStatusStore
    from .repo_ops import SupportsRepoOps


REPO_ID_PATTERN: Final = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
DEFAULT_REPO_ID: Final = "ruyisdk"
DEFAULT_REPO_NAME: Final = "RuyiSDK official repository"
DEFAULT_REPO_PRIORITY: Final = 0


@dataclass(frozen=True)
class RepoEntry:
    """A configured pointer to a single metadata repository."""

    id: str
    name: str
    remote: str | None
    branch: str
    local_path: str | None
    priority: int
    active: bool
    is_system: bool = False

    def resolve_root(self, cache_root: str | os.PathLike[str]) -> str:
        """Return the local checkout path for this repo entry."""
        if self.local_path is not None:
            return self.local_path
        return os.path.join(cache_root, "repos", self.id)

    @classmethod
    def from_legacy_config(cls, gc: "GlobalConfig") -> "RepoEntry":
        """Construct the default RepoEntry from the existing GlobalConfig
        repo fields (backward-compatible single-repo path)."""
        from ..config import DEFAULT_REPO_BRANCH, DEFAULT_REPO_URL

        return cls(
            id=DEFAULT_REPO_ID,
            name=DEFAULT_REPO_NAME,
            remote=gc.override_repo_url or DEFAULT_REPO_URL,
            branch=gc.override_repo_branch or DEFAULT_REPO_BRANCH,
            local_path=gc.override_repo_dir,
            priority=gc.repo_priority,
            active=gc.is_default_repo_active,
        )

    def make_metadata_repo(self, gc: "SupportsRepoOps") -> "MetadataRepo":
        """Construct a MetadataRepo from this entry's fields."""
        root = self.resolve_root(str(gc.cache_root))
        return MetadataRepo(
            gc,
            root=root,
            remote=self.remote or "",
            branch=self.branch,
            repo_id=self.id,
            repo_name=self.name,
        )

    def to_porcelain(self) -> "PorcelainRepoEntryV1":
        return {
            "ty": PorcelainEntityType.RepoEntryV1,
            "id": self.id,
            "name": self.name,
            "remote": self.remote,
            "branch": self.branch,
            "local_path": self.local_path,
            "priority": self.priority,
            "active": self.active,
            "is_system": self.is_system,
        }


class RepoConfigV0Type(TypedDict):
    dist: str
    doc_uri: "NotRequired[str]"


def validate_repo_config_v0(x: object) -> TypeGuard[RepoConfigV0Type]:
    if not isinstance(x, dict):
        return False
    if "ruyi-repo" in x:
        return False
    if "dist" not in x or not isinstance(x["dist"], str):
        return False
    if "doc_uri" in x and not isinstance(x["doc_uri"], str):
        return False
    return True


class RepoConfigV1Repo(TypedDict):
    doc_uri: "NotRequired[str]"
    id: "NotRequired[str]"
    name: "NotRequired[str]"


class RepoConfigV1Mirror(TypedDict):
    id: str
    urls: list[str]


class RepoConfigV1Telemetry(TypedDict):
    id: str
    scope: TelemetryScopeConfig
    url: str


RepoConfigV1Type = TypedDict(
    "RepoConfigV1Type",
    {
        "ruyi-repo": str,
        "repo": "NotRequired[RepoConfigV1Repo]",
        "mirrors": list[RepoConfigV1Mirror],
        "telemetry": "NotRequired[list[RepoConfigV1Telemetry]]",
    },
)


def validate_repo_config_v1(x: object) -> TypeGuard[RepoConfigV1Type]:
    if not isinstance(x, dict):
        return False
    x = cast(dict[str, object], x)
    if x.get("ruyi-repo", "") != "v1":
        return False
    return True


MIRROR_ID_RUYI_DIST: Final = "ruyi-dist"


class RepoConfig:
    def __init__(
        self,
        mirrors: list[RepoConfigV1Mirror],
        repo: RepoConfigV1Repo | None,
        telemetry_apis: list[RepoConfigV1Telemetry] | None,
    ) -> None:
        self.mirrors = {x["id"]: x["urls"] for x in mirrors}
        self.repo = repo

        self.telemetry_apis: dict[str, RepoConfigV1Telemetry]
        if telemetry_apis is not None:
            self.telemetry_apis = {x["id"]: x for x in telemetry_apis}
        else:
            self.telemetry_apis = {}

    @classmethod
    def from_object(cls, obj: object) -> "RepoConfig":
        if not isinstance(obj, dict):
            raise ValueError("repo config must be a dict")
        if "ruyi-repo" in obj:
            return cls.from_v1(cast(object, obj))
        return cls.from_v0(cast(object, obj))

    @classmethod
    def from_v0(cls, obj: object) -> "RepoConfig":
        if not validate_repo_config_v0(obj):
            # TODO: more detail in the error message
            raise RuntimeError("malformed v0 repo config")

        v1_mirrors: list[RepoConfigV1Mirror] = [
            {
                "id": MIRROR_ID_RUYI_DIST,
                "urls": [urljoin_for_sure(obj["dist"], "dist/")],
            },
        ]

        v1_repo: RepoConfigV1Repo | None = None
        if "doc_uri" in obj:
            v1_repo = {
                "doc_uri": obj["doc_uri"],
            }

        return cls(v1_mirrors, v1_repo, None)

    @classmethod
    def from_v1(cls, obj: object) -> "RepoConfig":
        if not validate_repo_config_v1(obj):
            # TODO: more detail in the error message
            raise RuntimeError("malformed v1 repo config")
        return cls(obj["mirrors"], obj.get("repo"), obj.get("telemetry"))

    @property
    def repo_id(self) -> str:
        if self.repo is not None and "id" in self.repo:
            return self.repo["id"]
        return "ruyisdk"

    @property
    def repo_name(self) -> str:
        if self.repo is not None and "name" in self.repo:
            return self.repo["name"]
        return "RuyiSDK official repository"

    def get_dist_urls_for_file(self, logger: RuyiLogger, url: str) -> list[str]:
        u = parse.urlparse(url)
        path = u.path.lstrip("/")
        match u.scheme:
            case "":
                return self.get_mirror_urls_for_file(MIRROR_ID_RUYI_DIST, path)
            case "mirror":
                return self.get_mirror_urls_for_file(u.netloc, path)
            case "http" | "https":
                # pass-through known protocols
                return [url]
            case _:
                # deny others
                logger.W(
                    _("unrecognized dist URL scheme: {scheme}").format(scheme=u.scheme)
                )
                return []

    def get_mirror_urls_for_file(self, mirror_id: str, path: str) -> list[str]:
        mirror_urls = self.mirrors.get(mirror_id, [])
        return [parse.urljoin(base, path) for base in mirror_urls]

    def get_telemetry_api_url(self, scope: TelemetryScopeConfig) -> str | None:
        for api_decl in self.telemetry_apis.values():
            if api_decl.get("scope", "") == scope:
                return api_decl.get("url", None)
        return None


class ArchProfileStore:
    def __init__(self, phctx: PluginHostContext[Any, Any], arch: str) -> None:
        self._arch = arch
        plugin_id = f"ruyi-profile-{arch}"
        self._provider = PluginProfileProvider(phctx, plugin_id)
        self._init_cache()

    def _init_cache(self) -> None:
        self._profiles_cache: dict[str, ProfileProxy] = {}
        for profile_id in self._provider.list_all_profile_ids():
            self._profiles_cache[profile_id] = ProfileProxy(
                self._provider, self._arch, profile_id
            )

    def __contains__(self, profile_id: str) -> bool:
        return profile_id in self._profiles_cache

    def __getitem__(self, profile_id: str) -> ProfileProxy:
        try:
            return self._profiles_cache[profile_id]
        except KeyError as e:
            raise KeyError(
                f"profile '{profile_id}' is not supported by this arch"
            ) from e

    def get(self, profile_id: str) -> ProfileProxy | None:
        return self._profiles_cache.get(profile_id)

    def iter_profiles(self) -> Iterable[ProfileProxy]:
        return self._profiles_cache.values()


class MetadataRepo(ProvidesPackageManifests):
    def __init__(
        self,
        gc: "SupportsRepoOps",
        *,
        root: str,
        remote: str,
        branch: str,
        repo_id: str = DEFAULT_REPO_ID,
        repo_name: str = DEFAULT_REPO_NAME,
    ) -> None:
        self._gc = gc
        self.root = root
        self.remote = remote
        self.branch = branch
        self._repo_id = repo_id
        self._repo_name = repo_name
        self.repo: Repository | None = None

        self._cfg: RepoConfig | None = None
        self._cfg_initialized = False
        self._pkgs: dict[str, dict[str, BoundPackageManifest]] = {}
        self._categories: dict[str, dict[str, dict[str, BoundPackageManifest]]] = {}
        self._slug_cache: dict[str, BoundPackageManifest] = {}
        self._supported_arches: set[str] | None = None
        self._arch_profile_stores: dict[str, ArchProfileStore] = {}
        self._news_cache: NewsItemStore | None = None
        self._plugin_host_ctx = PluginHostContext.new(
            gc.logger,
            self.plugin_root,
            locale=gc.lang_code,
            message_store_factory=lambda: self.messages,
        )
        self._plugin_fn_evaluator = self._plugin_host_ctx.make_evaluator()

    @classmethod
    def from_global_config(cls, gc: "GlobalConfig") -> "MetadataRepo":
        """Factory that preserves the current single-repo construction path.

        All existing call sites that used ``MetadataRepo(gc)`` should use
        this instead.

        .. deprecated::
            Use ``RepoEntry.make_metadata_repo()`` or the CompositeRepo
            via ``GlobalConfig.repo`` instead.
        """
        import warnings

        warnings.warn(
            "MetadataRepo.from_global_config() is deprecated; "
            "use RepoEntry.make_metadata_repo() or GlobalConfig.repo instead",
            DeprecationWarning,
            stacklevel=2,
        )
        return cls(
            gc,
            root=gc.get_repo_dir(),
            remote=gc.get_repo_url(),
            branch=gc.get_repo_branch(),
        )

    @property
    def repo_id(self) -> str:
        return self._repo_id

    @property
    def repo_name(self) -> str:
        return self._repo_name

    @property
    def logger(self) -> RuyiLogger:
        return self._gc.logger

    @property
    def plugin_root(self) -> pathlib.Path:
        return pathlib.Path(self.root) / "plugins"

    def iter_plugin_ids(self) -> Iterable[str]:
        try:
            for p in self.plugin_root.iterdir():
                if p.is_dir():
                    yield p.name
        except (FileNotFoundError, NotADirectoryError):
            pass

    def get_from_plugin(self, plugin_id: str, key: str) -> object | None:
        return self._plugin_host_ctx.get_from_plugin(plugin_id, key)

    def eval_plugin_fn(
        self,
        function: object,
        *args: object,
        **kwargs: object,
    ) -> object:
        """Evaluates a function from a plugin.

        NOTE: There is security implication for the unsandboxed plugin backend,
        which provides **NO GUARDS** against arbitrary inputs for the ``function``
        argument because there is **no sandbox**."""

        return self._plugin_fn_evaluator.eval_function(function, *args, **kwargs)

    def ensure_git_repo(self) -> Repository:
        if self.repo is not None:
            return self.repo

        if os.path.exists(self.root):
            try:
                self.repo = Repository(self.root)
                return self.repo
            except GitError as e:
                # The directory exists but pygit2 cannot open it as a Git
                # repository. Only now (on the failure path) do we gather the
                # extra, potentially expensive diagnostics.
                entries = os.listdir(self.root) if os.path.isdir(self.root) else None
                self.logger.D(
                    f"invalid git repo at {self.root!r}: exists but "
                    f"Repository() failed: {e}; "
                    f"isdir={os.path.isdir(self.root)}, "
                    f"entries={None if entries is None else len(entries)}, "
                    f"discover={discover_repository(self.root)}"
                )

                if entries is not None and not entries:
                    # An empty directory is as-good-as-not-present: fall
                    # through to the clone path below to self-heal.
                    self.logger.D("repo dir exists but is empty; cloning afresh")
                else:
                    # A non-empty but invalid directory. This is what a corrupt
                    # cache or a timeout-killed update looks like. We cannot
                    # safely introspect the remote or clean up on the user's
                    # behalf, so abort with an actionable message.
                    self.logger.F(
                        _(
                            "the package repository at [yellow]{root}[/] is not a valid Git repository"
                        ).format(root=self.root)
                    )
                    self.logger.I(
                        _(
                            "it may be corrupt or left incomplete by an interrupted update"
                        )
                    )
                    self.logger.I(
                        _(
                            "please remove [yellow]{root}[/] and re-run [green]ruyi update[/]"
                        ).format(root=self.root)
                    )
                    raise SystemExit(1) from e

        self.logger.I(
            _("the package repository does not exist at [yellow]{root}[/]").format(
                root=self.root
            )
        )
        self.logger.I(
            _("cloning from [cyan link={remote}]{remote}[/]").format(remote=self.remote)
        )

        with RemoteGitProgressIndicator() as pr:
            repo = clone_repository(
                self.remote,
                self.root,
                checkout_branch=self.branch,
                callbacks=pr,
            )
            # pygit2's type info is incomplete as of 1.16.0, and pyright
            # will not look at the typeshed stub for the appropriate signature
            # because pygit2 has the py.typed marker. Workaround the error for
            # now by explicitly casting to the right runtime type.
            self.repo = cast(Repository, repo)  # type: ignore[redundant-cast]

        # reinit config after cloning
        self._cfg_initialized = False
        self._read_config(False)

        return self.repo

    def sync(self) -> None:
        if not self.remote:
            # Local-only repo: no git remote to sync from; just reload metadata.
            self._gc.logger.D(
                _("skipping sync for local-only repo '{id}'").format(
                    id=self._repo_id,
                )
            )
            self._cfg_initialized = False
            self._read_config(False)
            return

        self._gc.logger.I(_("updating the package repository"))

        repo = self.ensure_git_repo()

        # only manage the repo settings on the user's behalf if the user
        # has not overridden the repo directory themselves
        allow_auto_management = not self._gc.have_overridden_repo_dir

        pull_ff_or_die(
            self.logger,
            repo,
            "origin",
            self.remote,
            self.branch,
            allow_auto_management=allow_auto_management,
        )

        self._gc.logger.I(_("package repository is updated"))

    @property
    def global_config(self) -> "SupportsRepoOps":
        return self._gc

    @property
    def config(self) -> RepoConfig:
        x = self._read_config(True)
        assert x is not None
        return x

    @property
    def maybe_config(self) -> RepoConfig | None:
        """Like ``config``, but does not pull down the repo in case the repo is
        not locally present at invocation time."""
        return self._read_config(False)

    def _read_config(self, ensure_if_not_existing: bool) -> RepoConfig | None:
        if self._cfg_initialized:
            return self._cfg

        if ensure_if_not_existing:
            self.ensure_git_repo()

        # we can read the config file directly because we're operating from a
        # working tree (as opposed to a bare repo)
        #
        # this is a fake loop (that "loops" only once)
        # here it's only for being able to use break's
        while True:
            try:
                with open(os.path.join(self.root, "config.toml"), "rb") as fp:
                    obj = tomllib.load(fp)
                    break
            except FileNotFoundError:
                pass

            self._cfg_initialized = True
            return None

        self._cfg_initialized = True
        self._cfg = RepoConfig.from_object(obj)
        return self._cfg

    @cached_property
    def messages(self) -> RepoMessageStore:
        self.ensure_git_repo()

        obj: dict[str, object] = {}
        try:
            with open(os.path.join(self.root, "messages.toml"), "rb") as fp:
                obj = tomllib.load(fp)
        except FileNotFoundError:
            pass

        return RepoMessageStore.from_object(obj)

    def iter_pkg_manifests(
        self,
        ensure_repo: bool = True,
    ) -> Iterable[BoundPackageManifest]:
        if ensure_repo:
            self.ensure_git_repo()

        # Try the name "packages" first, because it's possible that some
        # non-manifest things will arrive in the package directories in the
        # future. Keep probing the old "manifests" name until 0.51.0.
        #
        # TODO: remove the "manifests" alias after 0.50.0 branch is cut.
        for pkg_dir_name in ("packages", "manifests"):
            manifests_dir = os.path.join(self.root, pkg_dir_name)
            try:
                manifests_dir_iter = os.scandir(manifests_dir)
            except FileNotFoundError:
                continue

            for f in manifests_dir_iter:
                if not f.is_dir():
                    continue
                yield from self._iter_pkg_manifests_from_category(f.path)
            # Only process the first matched directory
            return

    def _iter_pkg_manifests_from_category(
        self,
        category_dir: str,
    ) -> Iterable[BoundPackageManifest]:
        self.ensure_git_repo()

        category = os.path.basename(category_dir)

        # all valid semver strings start with a number
        for f in glob.iglob("*/[0-9]*.toml", root_dir=category_dir):
            pkg_name, pkg_ver = os.path.split(f)
            pkg_ver = pkg_ver[:-5]  # strip the ".toml" suffix

            try:
                pkg_sv = Version.parse(pkg_ver)
            except ValueError:
                self.logger.W(
                    _("ignoring manifest with malformed SemVer '{ver}': {path}").format(
                        ver=rich_escape(pkg_ver),
                        path=rich_escape(os.path.join(category_dir, f)),
                    )
                )
                continue

            with open(os.path.join(category_dir, f), "rb") as fp:
                yield BoundPackageManifest(
                    category,
                    pkg_name,
                    pkg_sv,
                    cast(InputPackageManifestType, tomllib.load(fp)),
                    self,
                )

    def get_supported_arches(self) -> list[str]:
        if self._supported_arches is not None:
            return list(self._supported_arches)

        res: set[str] = set()
        for plugin_id in self.iter_plugin_ids():
            if plugin_id.startswith("ruyi-profile-"):
                res.add(plugin_id[13:])
        self._supported_arches = res
        return list(res)

    def get_profile(self, name: str) -> ProfileProxy | None:
        # TODO: deprecate this after making sure every call site has gained
        # arch-awareness
        for arch in self.get_supported_arches():
            store = self.ensure_profile_store_for_arch(arch)
            if p := store.get(name):
                return p
        return None

    def get_profile_for_arch(self, arch: str, name: str) -> ProfileProxy | None:
        store = self.ensure_profile_store_for_arch(arch)
        return store.get(name)

    def iter_profiles_for_arch(self, arch: str) -> Iterable[ProfileProxy]:
        store = self.ensure_profile_store_for_arch(arch)
        return store.iter_profiles()

    def ensure_profile_store_for_arch(self, arch: str) -> ArchProfileStore:
        if arch in self._arch_profile_stores:
            return self._arch_profile_stores[arch]

        self.ensure_git_repo()
        store = ArchProfileStore(self._plugin_host_ctx, arch)
        self._arch_profile_stores[arch] = store
        return store

    def ensure_pkg_cache(
        self,
        ensure_repo: bool = True,
    ) -> None:
        if self._pkgs:
            return

        if ensure_repo:
            self.ensure_git_repo()

        cache_by_name: dict[str, dict[str, BoundPackageManifest]] = {}
        cache_by_category: dict[str, dict[str, dict[str, BoundPackageManifest]]] = {}
        slug_cache: dict[str, BoundPackageManifest] = {}
        for pm in self.iter_pkg_manifests(ensure_repo=ensure_repo):
            if pm.name not in cache_by_name:
                cache_by_name[pm.name] = {}
            cache_by_name[pm.name][pm.ver] = pm

            if pm.category not in cache_by_category:
                cache_by_category[pm.category] = {pm.name: {}}
            if pm.name not in cache_by_category[pm.category]:
                cache_by_category[pm.category][pm.name] = {}
            cache_by_category[pm.category][pm.name][pm.ver] = pm

            if pm.slug:
                slug_cache[pm.slug] = pm

        self._pkgs = cache_by_name
        self._categories = cache_by_category
        self._slug_cache = slug_cache

    def iter_pkgs(
        self,
        ensure_repo: bool = True,
    ) -> Iterable[tuple[str, str, dict[str, BoundPackageManifest]]]:
        if not self._pkgs:
            self.ensure_pkg_cache(ensure_repo=ensure_repo)

        for cat, cat_pkgs in self._categories.items():
            for pkg_name, pkg_vers in cat_pkgs.items():
                yield (cat, pkg_name, pkg_vers)

    def get_pkg_by_slug(
        self,
        slug: str,
        ensure_repo: bool = True,
    ) -> BoundPackageManifest | None:
        if not self._pkgs:
            self.ensure_pkg_cache(ensure_repo=ensure_repo)

        return self._slug_cache.get(slug)

    def iter_pkg_vers(
        self,
        name: str,
        category: str | None = None,
        ensure_repo: bool = True,
    ) -> Iterable[BoundPackageManifest]:
        if not self._pkgs:
            self.ensure_pkg_cache(ensure_repo=ensure_repo)

        if category is not None:
            return self._categories[category][name].values()
        return self._pkgs[name].values()

    def get_pkg(
        self,
        name: str,
        category: str,
        ver: str,
        *,
        ensure_repo: bool = True,
    ) -> BoundPackageManifest | None:
        if not self._pkgs:
            self.ensure_pkg_cache(ensure_repo=ensure_repo)

        try:
            return self._categories[category][name][ver]
        except KeyError:
            return None

    def get_pkg_latest_ver(
        self,
        name: str,
        category: str | None = None,
        include_prerelease_vers: bool = False,
        ensure_repo: bool = True,
    ) -> BoundPackageManifest:
        if not self._pkgs:
            self.ensure_pkg_cache(ensure_repo=ensure_repo)

        if category is not None:
            pkgset = self._categories[category]
        else:
            pkgset = self._pkgs

        all_semvers = [pm.semver for pm in pkgset[name].values()]
        if not include_prerelease_vers:
            all_semvers = [sv for sv in all_semvers if not is_prerelease(sv)]
        latest_ver = max(all_semvers)
        return pkgset[name][str(latest_ver)]

    def get_distfile_urls(self, decl: DistfileDecl) -> list[str]:
        urls_to_expand: list[str] = []
        if not decl.is_restricted("mirror"):
            urls_to_expand.append(f"mirror://{MIRROR_ID_RUYI_DIST}/{decl.name}")

        if decl.urls:
            urls_to_expand.extend(decl.urls)

        cfg = self.config
        return list(
            itertools.chain(
                *(
                    cfg.get_dist_urls_for_file(self.logger, url)
                    for url in urls_to_expand
                )
            )
        )

    def _ensure_news_cache(
        self,
        rs_store: "NewsReadStatusStore",
        ensure_repo: bool = True,
    ) -> None:
        if self._news_cache is not None:
            return

        if ensure_repo:
            self.ensure_git_repo()
        news_dir = os.path.join(self.root, "news")

        rs_store.load()

        cache = NewsItemStore(rs_store)
        try:
            for f in glob.iglob("*.md", root_dir=news_dir):
                with open(os.path.join(news_dir, f), "r", encoding="utf-8") as fp:
                    try:
                        contents = fp.read()
                    except UnicodeDecodeError:
                        self.logger.W(
                            _("UnicodeDecodeError: {path}").format(
                                path=os.path.join(news_dir, f)
                            )
                        )
                        continue
                    cache.add(f, contents)  # may fail but failures are harmless
        except FileNotFoundError:
            pass

        cache.finalize()
        self._news_cache = cache

    def news_store(
        self,
        rs_store: "NewsReadStatusStore",
        ensure_repo: bool = True,
    ) -> NewsItemStore:
        if self._news_cache is None:
            self._ensure_news_cache(rs_store, ensure_repo=ensure_repo)
        assert self._news_cache is not None
        return self._news_cache

    def run_plugin_cmd(self, cmd_name: str, args: list[str]) -> int:
        plugin_id = f"ruyi-cmd-{cmd_name.lower()}"

        plugin_entrypoint = self._plugin_host_ctx.get_from_plugin(
            plugin_id,
            "plugin_cmd_main_v1",
            is_cmd_plugin=True,  # allow access to host FS for command plugins
        )
        if plugin_entrypoint is None:
            raise RuntimeError(f"cmd entrypoint not found in plugin '{plugin_id}'")

        ret = self.eval_plugin_fn(plugin_entrypoint, args)
        if not isinstance(ret, int):
            self.logger.W(
                _(
                    "unexpected return type of cmd plugin '{plugin_id}': {type} is not int."
                ).format(
                    plugin_id=plugin_id,
                    type=type(ret),
                )
            )
            self.logger.I(_("forcing return code to 1; the plugin should be fixed"))
            ret = 1
        return ret

    @cached_property
    def entity_store(self) -> EntityStore:
        """Get the entity store for this repository."""
        return EntityStore(
            self.logger,
            FSEntityProvider(self.logger, pathlib.Path(self.root) / "entities"),
            MetadataRepoEntityProvider(self),
            ProfileEntityProvider(self),
        )

    def get_telemetry_api_url(self, scope: TelemetryScopeConfig) -> str | None:
        # do not clone the metadata repo if it is absent, in case the user
        # is simply trying trivial commands like `ruyi version`.
        if repo_cfg := self.maybe_config:
            return repo_cfg.get_telemetry_api_url(scope)
        return None


PACKAGE_ENTITY_TYPE = "pkg"
PACKAGE_ENTITY_TYPE_SCHEMA = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "required": ["pkg"],
    "properties": {
        "pkg": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "display_name": {"type": "string"},
                "name": {"type": "string"},
                "category": {"type": "string"},
            },
            "required": ["id", "display_name", "name", "category"],
        },
        "related": {
            "type": "array",
            "description": "List of related entity references",
            "items": {"type": "string", "pattern": "^.+:.+"},
        },
        "unique_among_type_during_traversal": {
            "type": "boolean",
            "description": "Whether this entity should be unique among all entities of the same type during traversal",
        },
    },
}


class PackageEntityData(TypedDict):
    id: str
    display_name: str
    name: str
    category: str


class PackageEntity(TypedDict):
    pkg: PackageEntityData
    related: "NotRequired[list[str]]"
    unique_among_type_during_traversal: "NotRequired[bool]"


class MetadataRepoEntityProvider(BaseEntityProvider):
    def __init__(self, repo: MetadataRepo) -> None:
        super().__init__()
        self._repo = repo

    def discover_schemas(self) -> dict[str, object]:
        return {
            PACKAGE_ENTITY_TYPE: PACKAGE_ENTITY_TYPE_SCHEMA,
        }

    def load_entities(
        self,
        entity_types: Sequence[str],
    ) -> Mapping[str, Mapping[str, Mapping[str, Any]]]:
        result: dict[str, Mapping[str, Mapping[str, Any]]] = {}
        for ty in entity_types:
            if ty == PACKAGE_ENTITY_TYPE:
                result[ty] = self._load_package_entities()
        return result

    def _load_package_entities(self) -> dict[str, PackageEntity]:
        result: dict[str, PackageEntity] = {}
        for cat, pkg_name, pkg_vers in self._repo.iter_pkgs():
            full_name = f"{cat}/{pkg_name}"
            relations = []

            # see if all versions of the package are toolchains and share the
            # same arch
            tc_arch: str | None = None
            for pkg_ver in pkg_vers.values():
                if tm := pkg_ver.toolchain_metadata:
                    if tc_arch is None:
                        tc_arch = tm.target_arch
                        continue
                    if tc_arch != tm.target_arch:
                        tc_arch = None
                        break
                else:
                    break
            if tc_arch is not None:
                # this is a toolchain package, add the arch as a related entity
                relations.append(f"arch:{tc_arch}")

            # similarly, check for the emulator kind
            emu_arches: set[str] | None = None
            for pkg_ver in pkg_vers.values():
                if em := pkg_ver.emulator_metadata:
                    pkg_ver_arches: set[str] = set()
                    for p in em.programs:
                        pkg_ver_arches.update(p.supported_arches)
                    if emu_arches is None:
                        emu_arches = pkg_ver_arches
                        continue
                    if emu_arches != pkg_ver_arches:
                        emu_arches = emu_arches.intersection(pkg_ver_arches)
                else:
                    break
            if emu_arches is not None:
                for emu_arch in emu_arches:
                    relations.append(f"arch:{emu_arch}")

            result[full_name] = {
                "pkg": {
                    "id": full_name,
                    "display_name": full_name,
                    "name": pkg_name,
                    "category": cat,
                },
                "related": relations,
            }
        return result


class PorcelainRepoEntryV1(PorcelainEntity):
    id: str
    name: str
    remote: str | None
    branch: str
    local_path: str | None
    priority: int
    active: bool
    is_system: bool
