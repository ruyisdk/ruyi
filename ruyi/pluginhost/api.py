from collections.abc import Callable
from contextlib import AbstractContextManager
from functools import cached_property
import pathlib
import subprocess
import time
import tomllib
from typing import TYPE_CHECKING, Any, Literal, TypeVar, cast, overload

from rich.console import Console, RenderableType

from ..cli import user_input
from ..log import RuyiLogger
from ..version import RUYI_SEMVER
from .jinja2_api import RuyiPluginJinja2API
from .paths import resolve_ruyi_load_path

if TYPE_CHECKING:
    from .build_api import RuyiBuildRecipeAPI
    from .ctx import PluginHostContext, PluginLoadMode
    from .traits import SupportsEvalFunction, SupportsGetOption

T = TypeVar("T")
U = TypeVar("U")


class RuyiHostAPI:
    def __init__(
        self,
        phctx: "PluginHostContext[SupportsGetOption, SupportsEvalFunction]",
        this_file: pathlib.Path,
        this_plugin_dir: pathlib.Path,
        allow_host_fs_access: bool,
    ) -> None:
        self._phctx = phctx
        self._this_file = this_file
        self._this_plugin_dir = this_plugin_dir
        self._ev = phctx.make_evaluator()
        self._allow_host_fs_access = allow_host_fs_access

        self._logger = RuyiPluginLogger(self._phctx.host_logger)
        # TODO: unify into the plugin logger
        self._host_logger = self._phctx.host_logger

    @property
    def ruyi_version(self) -> str:
        return RUYI_SEMVER

    @property
    def ruyi_plugin_api_rev(self) -> int:
        return 1

    def load_toml(self, path: str) -> object:
        resolved_path = resolve_ruyi_load_path(
            path,
            self._phctx.plugin_root,
            True,
            self._this_file,
            self._allow_host_fs_access,
            recipe_project_root=self._phctx.recipe_project_root,
        )
        with open(resolved_path, "rb") as f:
            return tomllib.load(f)

    @property
    def log(self) -> "RuyiPluginLogger":
        return self._logger

    def cli_ask_for_choice(self, prompt: str, choice_texts: list[str]) -> int:
        return user_input.ask_for_choice(self._host_logger, prompt, choice_texts)

    def cli_ask_for_file(self, prompt: str) -> str:
        return user_input.ask_for_file(self._host_logger, prompt)

    def cli_ask_for_kv_choice(self, prompt: str, choices_kv: dict[str, str]) -> str:
        return user_input.ask_for_kv_choice(self._host_logger, prompt, choices_kv)

    def cli_ask_for_yesno_confirmation(
        self,
        prompt: str,
        default: bool = False,
    ) -> bool:
        return user_input.ask_for_yesno_confirmation(self._host_logger, prompt, default)

    @overload
    def call_subprocess_argv(
        self,
        argv: list[str],
        *,
        capture_output: Literal[False] = False,
    ) -> int: ...

    @overload
    def call_subprocess_argv(
        self,
        argv: list[str],
        *,
        capture_output: Literal[True],
    ) -> tuple[int, str]: ...

    @overload
    def call_subprocess_argv(
        self,
        argv: list[str],
        *,
        capture_output: bool,
    ) -> int | tuple[int, str]: ...

    def call_subprocess_argv(
        self,
        argv: list[str],
        *,
        capture_output: bool = False,
    ) -> int | tuple[int, str]:
        """Return exit status, or (status, combined stdout/stderr) on capture."""
        if "call-subprocess-v1" not in self._phctx.capabilities:
            raise RuntimeError(
                "call_subprocess_argv is not available in this plugin context"
            )
        if capture_output:
            if "call-subprocess-capture-v1" not in self._phctx.capabilities:
                raise RuntimeError(
                    "call_subprocess_argv(capture_output=True) is not available in this plugin context"
                )

            # SECURITY: Ruyi's threat model considers repos to be trusted, so
            # are plugins, hence argv is considered trusted and not validated
            # here. shell=False is explicitly written down here even though it
            # is the default and expected behavior, to signify that the argv
            # does NOT need (and is wrong) to be shell-escaped in advance.
            #
            # Also because plugins are considered trusted, we also trust authors
            # to know to not make the subprocess produce so much output to exhaust
            # the plugin host's memory resources.
            result = subprocess.run(
                argv,
                check=False,
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
            )
            return result.returncode, result.stdout
        return subprocess.call(argv)

    def sleep(self, seconds: float, /) -> None:
        return time.sleep(seconds)

    def with_(
        self,
        cm: AbstractContextManager[T],
        fn: object | Callable[[T], U],
    ) -> U:
        with cm as obj:
            return cast(U, self._ev.eval_function(fn, obj))

    def has_feature(self, feature: str) -> bool:
        return feature in self._phctx.capabilities

    #########################################################################

    # Exported methods for the `i18n-v1` feature
    @cached_property
    def i18n(self) -> "RuyiPluginI18nAPI":
        return RuyiPluginI18nAPI(self._phctx)

    #########################################################################

    # Exported methods for the `jinja2-v1` feature
    @cached_property
    def jinja2(self) -> RuyiPluginJinja2API:
        if "jinja2-v1" not in self._phctx.capabilities:
            raise RuntimeError("RUYI.jinja2 is not available in this plugin context")
        return RuyiPluginJinja2API()

    #########################################################################

    # Exported methods for the `build-recipe-v1` feature
    @cached_property
    def build(self) -> "RuyiBuildRecipeAPI":
        if "build-recipe-v1" not in self._phctx.capabilities:
            raise RuntimeError(
                "RUYI.build is only available when loading a build recipe"
            )
        from .build_api import RuyiBuildRecipeAPI

        return RuyiBuildRecipeAPI(self._phctx, self._this_file)


class RuyiPluginI18nAPI:
    def __init__(
        self,
        phctx: "PluginHostContext[SupportsGetOption, SupportsEvalFunction]",
    ) -> None:
        self._phctx = phctx

    @property
    def locale(self) -> str:
        return self._phctx.locale

    def msg(self, msgid: str, locale: str | None = None) -> str | None:
        if not self._phctx.message_store:
            raise RuntimeError("message store is not available in this context")
        locale = locale or self.locale
        return self._phctx.message_store.get_message_template(msgid, locale)


def _ensure_str(message: RenderableType) -> None:
    if not isinstance(message, str):
        raise TypeError("message must be str in plugins")


class RuyiPluginLogger(RuyiLogger):
    def __init__(self, host_logger: RuyiLogger) -> None:
        self._h = host_logger

    @property
    def log_console(self) -> Console:
        return self._h.log_console

    def stdout(
        self,
        message: RenderableType,
        *objects: Any,
        sep: str = " ",
        end: str = "\n",
    ) -> None:
        _ensure_str(message)
        self._h.stdout(message, *objects, sep=sep, end=end)

    def D(
        self,
        message: RenderableType,
        *objects: Any,
        sep: str = " ",
        end: str = "\n",
        _stack_offset_delta: int = 0,
    ) -> None:
        _ensure_str(message)
        if _stack_offset_delta != 0:
            raise ValueError("_stack_offset_delta is not supported in plugins")
        self._h.D(message, *objects, sep=sep, end=end, _stack_offset_delta=1)

    def W(
        self,
        message: RenderableType,
        *objects: Any,
        sep: str = " ",
        end: str = "\n",
    ) -> None:
        _ensure_str(message)
        self._h.W(message, *objects, sep=sep, end=end)

    def I(  # noqa: E743 # the name intentionally mimics Android logging for brevity
        self,
        message: RenderableType,
        *objects: Any,
        sep: str = " ",
        end: str = "\n",
    ) -> None:
        _ensure_str(message)
        self._h.I(message, *objects, sep=sep, end=end)

    def F(
        self,
        message: RenderableType,
        *objects: Any,
        sep: str = " ",
        end: str = "\n",
    ) -> None:
        _ensure_str(message)
        self._h.F(message, *objects, sep=sep, end=end)


def _ruyi_plugin_rev(
    phctx: "PluginHostContext[SupportsGetOption, SupportsEvalFunction]",
    this_file: pathlib.Path,
    this_plugin_dir: pathlib.Path,
    allow_host_fs_access: bool,
    rev: object,
) -> RuyiHostAPI:
    if not isinstance(rev, int):
        raise TypeError("rev must be int in ruyi_plugin_rev calls")
    if rev != 1:
        raise ValueError(
            f"Ruyi plugin API revision {rev} is not supported by this Ruyi"
        )
    return RuyiHostAPI(
        phctx,
        this_file,
        this_plugin_dir,
        allow_host_fs_access,
    )


def make_ruyi_plugin_api_for_module(
    phctx: "PluginHostContext[SupportsGetOption, SupportsEvalFunction]",
    this_file: pathlib.Path,
    this_plugin_dir: pathlib.Path,
    load_mode: "PluginLoadMode",
) -> Callable[[object], RuyiHostAPI]:
    allow_host_fs_access = load_mode.allow_host_fs_access

    return lambda rev: _ruyi_plugin_rev(
        phctx,
        this_file,
        this_plugin_dir,
        allow_host_fs_access,
        rev,
    )
