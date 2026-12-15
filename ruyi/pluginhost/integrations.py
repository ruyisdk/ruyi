"""On-demand loading of integration plugin entrypoints."""

from collections.abc import Callable, Mapping, Sequence
from typing import cast

from ..ruyipkg.integrations.model import IntegrationCtx, ManagedFileSpec
from . import paths
from .ctx import PluginHostContext, PluginLoadMode
from .jinja2_api import RuyiPluginJinja2API
from .traits import SupportsEvalFunction, SupportsGetOption

ENTRYPOINT_NAME = "generate_integration_v1"


def load_integration_entrypoint(
    phctx: PluginHostContext[SupportsGetOption, SupportsEvalFunction],
    kind: str,
) -> Callable[[IntegrationCtx, Mapping[str, object]], Sequence[ManagedFileSpec]]:
    """Load the ``ruyi-integration-<kind>`` plugin entrypoint on demand."""
    plugin_id = f"ruyi-integration-{kind}"
    entrypoint_path = (
        paths.get_plugin_dir(plugin_id, phctx.plugin_root)
        / paths.PLUGIN_ENTRYPOINT_FILENAME
    )
    if not entrypoint_path.exists():
        raise RuntimeError(f"integration plugin '{plugin_id}' is missing")

    phctx.load_plugin(plugin_id, PluginLoadMode.PACKAGE_PLUGIN)
    entrypoint = phctx.get_from_plugin(plugin_id, ENTRYPOINT_NAME)
    if entrypoint is None:
        raise RuntimeError(
            f"integration plugin '{plugin_id}' does not export {ENTRYPOINT_NAME}"
        )
    if not callable(entrypoint):
        raise RuntimeError(
            f"integration plugin '{plugin_id}' entrypoint {ENTRYPOINT_NAME} "
            "is not callable"
        )

    plugin_entrypoint = cast(
        Callable[[IntegrationCtx], Sequence[ManagedFileSpec]],
        entrypoint,
    )
    jinja2_api = RuyiPluginJinja2API()

    def generate(
        ctx: IntegrationCtx,
        base_context: Mapping[str, object],
    ) -> Sequence[ManagedFileSpec]:
        with jinja2_api.bind_base_context(base_context):
            return plugin_entrypoint(ctx)

    return generate
